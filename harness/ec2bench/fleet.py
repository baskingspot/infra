"""Tag-scoped EC2 lifecycle operations."""

import logging
import os
from datetime import UTC, datetime
from typing import Any

import boto3

from ec2bench.config import Config

logger = logging.getLogger(__name__)

ACTIVE = ("pending", "running", "stopping", "stopped")


def tags(instance: dict[str, Any]) -> dict[str, str]:
    return {item["Key"]: item["Value"] for item in instance.get("Tags", [])}


def expiry(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else None


def reap_candidates(instances: list[dict[str, Any]], now: datetime) -> list[str]:
    return [
        instance["InstanceId"]
        for instance in instances
        if (expires := expiry(tags(instance).get("ExpiresAt"))) is None or expires <= now
    ]


class Fleet:
    def __init__(self, config: Config, client: Any = None) -> None:
        self.config = config
        self.client = client or self.session().client("ec2")
        self._instance_connect: Any = None

    @property
    def profile(self) -> str:
        """The AWS profile: AWS_PROFILE, then project.profile."""
        return os.environ.get("AWS_PROFILE", self.config.project["profile"])

    def session(self) -> boto3.Session:
        return boto3.Session(profile_name=self.profile, region_name=self.config.project["region"])

    def push_key(self, instance_id: str, user: str, public_key: str) -> None:
        """Send a public key with EC2 Instance Connect. The box accepts it for 60 seconds."""
        if self._instance_connect is None:
            self._instance_connect = self.session().client("ec2-instance-connect")
        self._instance_connect.send_ssh_public_key(
            InstanceId=instance_id, InstanceOSUser=user, SSHPublicKey=public_key
        )

    def instances(self) -> list[dict[str, Any]]:
        pages = self.client.get_paginator("describe_instances").paginate(
            Filters=[
                {"Name": "tag:Project", "Values": [self.config.project["name"]]},
                {"Name": "instance-state-name", "Values": list(ACTIVE)},
            ]
        )
        return [
            instance
            for page in pages
            for reservation in page["Reservations"]
            for instance in reservation["Instances"]
        ]

    def selected(self, names: list[str]) -> list[dict[str, Any]]:
        self.config.select(names)
        return [instance for instance in self.instances() if tags(instance).get("Target") in names]

    def one(self, target: str) -> dict[str, Any]:
        found = self.selected([target])
        if len(found) != 1:
            raise ValueError(f"Expected one instance for {target}, found {len(found)}")
        return found[0]

    def outputs(self) -> dict[str, Any]:
        """The launch templates that a launch needs.

        Resolved from AWS and the project configuration. OpenTofu state stays in
        the infrastructure checkout; the harness does not read it.
        """
        return {"launch_template_ids": self.templates()}

    def _launch_templates(self) -> dict[str, str]:
        project = self.config.project["name"]
        pages = self.client.get_paginator("describe_launch_templates").paginate(
            Filters=[{"Name": "tag:Project", "Values": [project]}]
        )
        return {
            template["LaunchTemplateName"]: template["LaunchTemplateId"]
            for page in pages
            for template in page["LaunchTemplates"]
        }

    def templates(self) -> dict[str, str]:
        """Launch template ID by key: <arch> for the base template, and
        <arch>/<placement> for a per-AZ or per-subnet template."""
        project = self.config.project["name"]
        found = self._launch_templates()
        arches = sorted(
            {target["arch"] for target in self.config.targets.values()},
            key=len,
            reverse=True,
        )
        result = {}
        for arch in arches:
            name = f"{project}-{arch}"
            if name in found:
                result[arch] = found[name]
        for name, template_id in found.items():
            prefix = f"{project}-"
            if not name.startswith(prefix):
                continue
            rest = name[len(prefix) :]
            for arch in arches:
                if rest.startswith(arch + "-"):
                    result[f"{arch}/{rest[len(arch) + 1 :]}"] = template_id
                    break
        return result

    def template(self, arch: str, az: str | None = None, subnet: str | None = None) -> str:
        """One launch template ID for an architecture and optional placement."""
        project = self.config.project["name"]
        found = self._launch_templates()
        names: list[str] = []
        if subnet is not None:
            names.append(f"{project}-{arch}-{subnet}")
        if az is not None:
            names.append(f"{project}-{arch}-{az}")
        if names:
            for name in names:
                if name in found:
                    return found[name]
            wanted = " or ".join(repr(name) for name in names)
            raise ValueError(
                f"No launch template {wanted} with Project={project!r}. "
                "Apply baskingspot/infra's stacks/base with per-AZ launch templates, "
                "or correct the target's az/subnet in bench.toml."
            )
        name = f"{project}-{arch}"
        if name in found:
            return found[name]
        raise ValueError(
            f"No launch template {name!r} with Project={project!r}. "
            "Apply baskingspot/infra's stacks/base, or correct project.name in bench.toml."
        )

    def launch(self, target: str, ttl: str, size: str | None) -> dict[str, Any]:
        lifetime = self.config.ttl(ttl)
        self.config.select([target])
        found = self.selected([target])
        if found:
            winner = self.converge(target, found)
            if winner["State"]["Name"] not in {"pending", "running"}:
                raise ValueError(f"{target} is stopped or stopping; terminate it before up")
            return winner
        target_config = self.config.targets[target]
        instance_type = target_config["instance_type"]
        if size:
            if not size.replace("-", "").isalnum():
                raise ValueError("Invalid instance size")
            instance_type = instance_type.split(".")[0] + "." + size
        values = {
            "Project": self.config.project["name"],
            "ManagedBy": "ec2bench",
            "Name": f"{self.config.project['name']}-{target}",
            "Target": target,
            "ExpiresAt": (datetime.now(UTC) + lifetime).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "Owner": self.config.fleet["default_owner"],
        }
        response = self.client.run_instances(
            MinCount=1,
            MaxCount=1,
            InstanceType=instance_type,
            LaunchTemplate={
                "LaunchTemplateId": self.template(
                    target_config["arch"], target_config.get("az"), target_config.get("subnet")
                ),
                "Version": "$Latest",
            },
            TagSpecifications=[
                {
                    "ResourceType": resource,
                    "Tags": [
                        {"Key": key, "Value": value}
                        for key, value in values.items()
                        if resource == "instance" or key in {"Project", "ManagedBy"}
                    ],
                }
                for resource in ("instance", "volume", "network-interface")
            ],
        )
        launched = response["Instances"][0]
        discovered = {instance["InstanceId"]: instance for instance in self.selected([target])}
        discovered.setdefault(launched["InstanceId"], launched)
        return self.converge(target, list(discovered.values()))

    def converge(self, target: str, instances: list[dict[str, Any]]) -> dict[str, Any]:
        winner = min(
            instances, key=lambda instance: (instance["LaunchTime"], instance["InstanceId"])
        )
        losers = [
            instance["InstanceId"]
            for instance in instances
            if instance["InstanceId"] != winner["InstanceId"]
        ]
        if losers:
            logger.warning(
                "Duplicate target %s: keep %s and terminate %s",
                target,
                winner["InstanceId"],
                ", ".join(losers),
            )
            self.terminate(losers)
        return winner

    def wait_running(self, instance_id: str) -> dict[str, Any]:
        self.client.get_waiter("instance_running").wait(
            InstanceIds=[instance_id], WaiterConfig={"Delay": 5, "MaxAttempts": 120}
        )
        response = self.client.describe_instances(InstanceIds=[instance_id])
        return response["Reservations"][0]["Instances"][0]

    def terminate(self, ids: list[str]) -> None:
        if ids:
            self.client.terminate_instances(InstanceIds=ids)

    def wait_terminated(self, ids: list[str]) -> None:
        """Wait until EC2 reports every listed instance as terminated."""
        if ids:
            self.client.get_waiter("instance_terminated").wait(
                InstanceIds=ids, WaiterConfig={"Delay": 5, "MaxAttempts": 120}
            )

    def extend(self, names: list[str], ttl: str) -> None:
        lifetime = self.config.ttl(ttl)
        ids = [instance["InstanceId"] for instance in self.selected(names)]
        value = (datetime.now(UTC) + lifetime).strftime("%Y-%m-%dT%H:%M:%SZ")
        if ids:
            self.client.create_tags(Resources=ids, Tags=[{"Key": "ExpiresAt", "Value": value}])

    def reap(self) -> list[str]:
        ids = reap_candidates(self.instances(), datetime.now(UTC))
        self.terminate(ids)
        return ids
