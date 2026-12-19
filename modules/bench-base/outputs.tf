# Stack outputs. The harness finds the launch templates by name and project
# tag and does not read these; an operator reads them, and the runbook's
# dry-run commands use the template IDs.

output "launch_template_ids" {
  description = "Launch template ID by key: <arch> for the base template, and <arch>/<availability_zone> or <arch>/<subnet_id> for per-placement templates. The arch keys match the arch field of a target in bench.toml."
  value       = { for key, template in aws_launch_template.bench : key => template.id }
}

output "launch_templates" {
  description = "Launch templates by key, with name, architecture, subnet ID and availability zone."
  value = {
    for key, spec in local.template_specs : key => {
      id                = aws_launch_template.bench[key].id
      name              = spec.name
      architecture      = spec.arch
      subnet_id         = spec.subnet_id
      availability_zone = spec.availability_zone == "" ? null : spec.availability_zone
    }
  }
}

output "subnet_ids_by_az" {
  description = "Subnet IDs keyed by availability zone when subnet_ids is a map; empty for list input."
  value       = local.subnets_by_az ? local.subnet_map : {}
}

output "security_group_id" {
  description = "ID of the egress-only security group of the boxes"
  value       = aws_security_group.box.id
}

output "user_data" {
  description = "The rendered NixOS configuration of the boxes"
  value       = local.user_data
}
