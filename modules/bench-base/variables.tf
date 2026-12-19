variable "project" {
  description = "Fleet name. It names the resources. It must equal project.name in bench.toml and the project of the bench-iam module."
  type        = string
}

variable "vpc_id" {
  description = "ID of the shared VPC. The module creates the fleet security group in this VPC and performs no VPC lookup."
  type        = string

  validation {
    condition     = can(regex("^vpc-", var.vpc_id))
    error_message = "vpc_id must start with vpc-."
  }
}

variable "subnet_ids" {
  description = "IDs of the shared public subnets. Pass a map of availability zone to subnet ID to create per-AZ launch templates. A list is accepted for compatibility: one subnet creates only the base template, and multiple subnets create per-subnet templates."
  type        = any

  validation {
    condition = (
      length(var.subnet_ids) > 0
      && (can(keys(var.subnet_ids)) || can([for value in var.subnet_ids : value]))
    )
    error_message = "subnet_ids must be a nonempty map of availability zone to subnet ID, or a nonempty list of subnet IDs."
  }

  validation {
    condition = (
      can(keys(var.subnet_ids))
      ? try(alltrue([
        for az, id in var.subnet_ids : can(regex("^subnet-", tostring(id)))
      ]), false)
      : try(alltrue([
        for id in var.subnet_ids : can(regex("^subnet-", tostring(id)))
      ]), false)
    )
    error_message = "Every subnet_ids value must start with subnet-."
  }

  validation {
    condition = (
      !can(keys(var.subnet_ids))
      || alltrue([for az in keys(var.subnet_ids) : can(regex("^[a-z0-9-]+$", tostring(az)))])
    )
    error_message = "When subnet_ids is a map, every key must be an availability zone name."
  }
}

variable "amis" {
  description = "AMI ID by EC2 architecture name (x86_64, arm64). Each key gets a launch template <project>-<key>, and it is the arch value of a target in bench.toml. The AMIs must be NixOS: the user_data is a NixOS configuration."
  type        = map(string)

  validation {
    condition     = length(var.amis) > 0 && alltrue([for arch in keys(var.amis) : contains(["x86_64", "arm64"], arch)])
    error_message = "The amis keys must be x86_64 and/or arm64."
  }
}

variable "image_owner" {
  description = "AWS account that publishes the AMIs. The default is the official NixOS publisher. bench-iam allows only AMIs from its image_owners."
  type        = string
  default     = "427812963091"
}

variable "image_version" {
  description = "Written to /etc/bench-image on each box. The harness waits for it to equal project.image_version in bench.toml. Change both when a box change matters to the harness."
  type        = string
}

variable "nixos_module" {
  description = "A NixOS module expression (for example the contents of a file that holds `{ pkgs, ... }: { environment.systemPackages = [ pkgs.perf ]; }`). The box configuration imports it. Use \"{ }\" for none."
  type        = string
  default     = "{ }"
}

variable "instance_profile_name" {
  description = "Instance profile of the boxes, from the bench-iam module of the same project. Its role lets the SSM agent register, which SSH needs."
  type        = string
}

variable "max_lifetime_hours" {
  description = "The TTL guard powers a box off this many hours after boot, whatever its ExpiresAt tag says. Keep it at or below the reaper_max_lifetime_hours of bench-iam and above fleet.max_ttl in bench.toml."
  type        = number
  default     = 24

  validation {
    condition     = var.max_lifetime_hours >= 1 && floor(var.max_lifetime_hours) == var.max_lifetime_hours
    error_message = "max_lifetime_hours must be a whole number of hours, 1 or more."
  }
}

variable "root_volume_gib" {
  description = "Size of the gp3 root volume, in GiB. bench-iam limits volumes to its max_volume_gib."
  type        = number
  default     = 20
}
