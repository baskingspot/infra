# Offline checks of the launch templates. The mock provider needs no AWS
# credentials.
# Run: tofu -chdir=infra/modules/bench-base test

variables {
  project    = "baskingspot-bench"
  vpc_id     = "vpc-0123456789abcdef0"
  subnet_ids = ["subnet-0123456789abcdef0"]
  amis = {
    x86_64 = "ami-0e78db03e0a4e1eb0"
    arm64  = "ami-0b1109b091092c6fe"
  }
  image_version         = "7"
  nixos_module          = "{ pkgs, ... }: { environment.systemPackages = [ pkgs.jq ]; }"
  instance_profile_name = "baskingspot-bench-box"
}

mock_provider "aws" {}

# The mock cannot vary by instance, so both AMIs get the same values. The
# owner and architecture filters of data.aws_ami.pinned run only in AWS.
override_data {
  target = data.aws_ami.pinned
  values = {
    root_device_name = "/dev/xvda"
  }
}

# No data.aws_vpc.default can supply this ID. The plan must use the explicit
# network inputs for both the fleet security group and every launch template.
run "plan_has_no_default_vpc_lookup" {
  command = plan

  assert {
    condition     = aws_security_group.box.vpc_id == "vpc-0123456789abcdef0"
    error_message = "The box security group must use var.vpc_id, not a default VPC lookup."
  }

  assert {
    condition = alltrue([
      for lt in aws_launch_template.bench :
      lt.network_interfaces[0].subnet_id == "subnet-0123456789abcdef0"
    ])
    error_message = "Every launch template must use the subnet from var.subnet_ids."
  }

  assert {
    condition = alltrue([
      for lt in aws_launch_template.bench :
      lt.network_interfaces[0].security_groups == toset([aws_security_group.box.id])
      && lt.network_interfaces[0].associate_public_ip_address == "true"
      && lt.network_interfaces[0].delete_on_termination == "true"
    ])
    error_message = "The primary interface must use the fleet security group, a public address, and termination cleanup."
  }
}

run "launch_templates" {
  command = plan

  assert {
    condition     = toset(keys(aws_launch_template.bench)) == toset(["x86_64", "arm64"])
    error_message = "Expected one launch template for x86_64 and one for arm64."
  }

  assert {
    condition     = aws_launch_template.bench["x86_64"].name == "baskingspot-bench-x86_64" && aws_launch_template.bench["arm64"].name == "baskingspot-bench-arm64"
    error_message = "Launch template names must be <project>-<arch>."
  }

  assert {
    condition = alltrue([
      for lt in aws_launch_template.bench :
      lt.instance_initiated_shutdown_behavior == "terminate"
      && lt.instance_type == null
      && lt.metadata_options[0].http_tokens == "required"
      && lt.metadata_options[0].instance_metadata_tags == "enabled"
      && lt.user_data == base64encode(output.user_data)
    ])
    error_message = "A launch template lost terminate-on-shutdown, IMDSv2, metadata tags, or the user_data."
  }

  assert {
    condition = alltrue([
      for lt in aws_launch_template.bench :
      lt.block_device_mappings[0].device_name == "/dev/xvda"
      && lt.block_device_mappings[0].ebs[0].volume_type == "gp3"
      && lt.block_device_mappings[0].ebs[0].volume_size == 20
    ])
    error_message = "The root volume must be gp3, 20 GiB, on the AMI root device."
  }

  assert {
    condition = alltrue([
      for lt in aws_launch_template.bench :
      toset([for spec in lt.tag_specifications : spec.resource_type]) == toset(["instance", "volume", "network-interface"])
      && alltrue([for spec in lt.tag_specifications : spec.tags == tomap({ Project = "baskingspot-bench", ManagedBy = "ec2bench" })])
    ])
    error_message = "Instances, volumes, and network interfaces must get Project and ManagedBy from the launch template."
  }

  # Nothing can connect in. SSH arrives through SSM, from the box itself.
  assert {
    condition     = aws_security_group.box.name == "baskingspot-bench-box" && length(aws_security_group.box.ingress) == 0
    error_message = "The security group must be <project>-box, with no inbound rule."
  }

  # No key pair: the only SSH keys are the ones EC2 Instance Connect pushes.
  assert {
    condition = alltrue([
      for lt in aws_launch_template.bench :
      lt.key_name == null
      && lt.iam_instance_profile[0].name == "baskingspot-bench-box"
    ])
    error_message = "A launch template names a key pair or lost the box instance profile."
  }

  # The operator interface: these outputs, with these shapes.
  assert {
    condition = (
      keys(output.launch_template_ids) == ["arm64", "x86_64"]
      && output.launch_template_ids["x86_64"] == aws_launch_template.bench["x86_64"].id
      && output.launch_template_ids["arm64"] == aws_launch_template.bench["arm64"].id
    )
    error_message = "launch_template_ids must map exactly x86_64 and arm64 to launch template IDs."
  }

  assert {
    condition     = output.security_group_id == aws_security_group.box.id
    error_message = "security_group_id must be the ID of the box security group."
  }

  # The rendered box configuration carries the fleet contract and the
  # project module, and no unrendered template syntax.
  assert {
    condition = (
      strcontains(output.user_data, "environment.etc.\"bench-image\".text = \"7\\n\";")
      && strcontains(output.user_data, "pkgs.jq")
      && strcontains(output.user_data, "programs.nix-ld.enable = true;")
      && strcontains(output.user_data, "systemd.timers.bench-ttl-guard")
      && strcontains(output.user_data, "max_lifetime_seconds=$((24 * 3600))")
      && strcontains(output.user_data, "-w '%%{http_code}'")
      && strcontains(output.user_data, "services.openssh.authorizedKeysCommand = \"/etc/ssh/eic_run_authorized_keys %u %f\";")
      && strcontains(output.user_data, "exec $${ec2InstanceConnect}/bin/eic_run_authorized_keys")
      && !strcontains(output.user_data, "amazon-ssm-agent.enable")
      && !startswith(output.user_data, "#!")
      && length(regexall("(?m)^###", output.user_data)) == 0
    )
    error_message = "The rendered user_data lost part of the fleet contract."
  }
}

run "rejects_empty_subnet_ids" {
  command = plan

  variables {
    subnet_ids = []
  }

  expect_failures = [var.subnet_ids]
}

run "accepts_multiple_subnet_ids" {
  command = plan

  variables {
    subnet_ids = ["subnet-0123456789abcdef0", "subnet-0fedcba9876543210"]
  }

  assert {
    condition = (
      contains(keys(aws_launch_template.bench), "x86_64")
      && contains(keys(aws_launch_template.bench), "x86_64/subnet-0123456789abcdef0")
      && contains(keys(aws_launch_template.bench), "x86_64/subnet-0fedcba9876543210")
      && aws_launch_template.bench["x86_64/subnet-0fedcba9876543210"].network_interfaces[0].subnet_id == "subnet-0fedcba9876543210"
      && aws_launch_template.bench["x86_64/subnet-0fedcba9876543210"].name == "baskingspot-bench-x86_64-subnet-0fedcba9876543210"
    )
    error_message = "A multi-subnet list must create per-subnet launch templates beside the base template."
  }
}

run "accepts_subnet_map_by_az" {
  command = plan

  variables {
    subnet_ids = {
      "us-west-2a" = "subnet-0123456789abcdef0"
      "us-west-2b" = "subnet-0fedcba9876543210"
    }
  }

  assert {
    condition = (
      aws_launch_template.bench["x86_64"].name == "baskingspot-bench-x86_64"
      && aws_launch_template.bench["x86_64"].network_interfaces[0].subnet_id == "subnet-0123456789abcdef0"
      && aws_launch_template.bench["x86_64/us-west-2a"].name == "baskingspot-bench-x86_64-us-west-2a"
      && aws_launch_template.bench["x86_64/us-west-2b"].name == "baskingspot-bench-x86_64-us-west-2b"
      && aws_launch_template.bench["x86_64/us-west-2b"].network_interfaces[0].subnet_id == "subnet-0fedcba9876543210"
      && aws_launch_template.bench["arm64/us-west-2b"].network_interfaces[0].subnet_id == "subnet-0fedcba9876543210"
    )
    error_message = "A subnet map must create per-AZ launch templates with the matching subnet."
  }

  assert {
    condition = (
      output.launch_templates["x86_64/us-west-2b"].availability_zone == "us-west-2b"
      && output.launch_templates["x86_64/us-west-2b"].subnet_id == "subnet-0fedcba9876543210"
      && output.launch_template_ids["x86_64/us-west-2b"] == aws_launch_template.bench["x86_64/us-west-2b"].id
      && output.subnet_ids_by_az["us-west-2b"] == "subnet-0fedcba9876543210"
    )
    error_message = "The module must expose the template, subnet and AZ for each placement."
  }
}

run "rejects_bad_subnet_map_key" {
  command = plan

  variables {
    subnet_ids = {
      "not an az" = "subnet-0123456789abcdef0"
    }
  }

  expect_failures = [var.subnet_ids]
}

run "rejects_empty_vpc_id" {
  command = plan

  variables {
    vpc_id = ""
  }

  expect_failures = [var.vpc_id]
}

run "rejects_invalid_vpc_id" {
  command = plan

  variables {
    vpc_id = "not-a-vpc"
  }

  expect_failures = [var.vpc_id]
}

run "rejects_empty_subnet_id" {
  command = plan

  variables {
    subnet_ids = [""]
  }

  expect_failures = [var.subnet_ids]
}

run "rejects_invalid_subnet_id" {
  command = plan

  variables {
    subnet_ids = ["not-a-subnet"]
  }

  expect_failures = [var.subnet_ids]
}

run "rejects_fractional_lifetime" {
  command = plan

  variables {
    max_lifetime_hours = 1.5
  }

  expect_failures = [var.max_lifetime_hours]
}
