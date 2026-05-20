import json
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from azure.core.exceptions import HttpResponseError
from azure.mgmt.compute import ComputeManagementClient
from azure.mgmt.compute.models import (
    CreationData,
    DataDisk,
    DiskCreateOption,
    DiskSku,
    HardwareProfile,
    ManagedDiskParameters,
    NetworkInterfaceReference,
    OSDisk,
    Plan,
    SecurityProfile,
    Snapshot,
    StorageProfile,
)
from azure.mgmt.network import NetworkManagementClient
from azure.mgmt.network.models import (
    AddressSpace,
    NetworkInterface,
    NetworkInterfaceIPConfiguration,
    NetworkSecurityGroup,
    PublicIPAddress,
    PublicIPAddressSku,
    SecurityRule,
    Subnet,
    VirtualNetwork,
)
from azure.mgmt.resource import ResourceManagementClient


ARM_SCOPE = "https://management.azure.com/.default"


class MigrationManager:
    INVENTORY_HEADERS = [
        "NAME",
        "RESOURCE_GROUP",
        "LOCATION",
        "OPERATING_SYSTEM",
        "SIZE",
        "OS_DISK_SKU",
        "DATA_DISK_SKUS",
        "VIRTUAL_NETWORK",
        "VNET_RG",
        "SUBNET",
        "PRIVATE_IP_ADDRESS",
        "PUBLIC_IP_ADDRESS",
        "AVAILABILITY_ZONE",
        "TAGS",
        "TARGET_VM_NAME",
        "TARGET_RESOURCE_GROUP",
        "TARGET_SIZE",
        "TARGET_VIRTUAL_NETWORK",
        "TARGET_VNET_RG",
        "TARGET_SUBNET",
        "TARGET_PRIVATE_IP_ADDRESS",
        "TARGET_PUBLIC_IP_ADDRESS",
        "TARGET_PUBLIC_IP_ENABLED",
        "TARGET_AVAILABILITY_ZONE",
        "TARGET_TAGS",
    ]

    def __init__(self, source_sub, target_sub, threads=4, source_credential=None, target_credential=None):
        if not source_credential or not target_credential:
            raise ValueError("Source and target credentials are required.")

        self.source_sub = source_sub
        self.target_sub = target_sub
        self.threads = threads
        self.source_credential = source_credential
        self.target_credential = target_credential

        self.source_compute_client = ComputeManagementClient(self.source_credential, self.source_sub)
        self.source_network_client = NetworkManagementClient(self.source_credential, self.source_sub)
        self.target_compute_client = ComputeManagementClient(self.target_credential, self.target_sub)
        self.target_network_client = NetworkManagementClient(self.target_credential, self.target_sub)
        self.target_resource_client = ResourceManagementClient(self.target_credential, self.target_sub)

        self.status = {}
        self.logs = []
        self.is_running = False
        self.lock = threading.Lock()
        self.shared_disk_registry = {}
        self._cancel_event = threading.Event()
        self._cancelled_vms: set = set()

    @classmethod
    def inventory_headers(cls):
        return cls.INVENTORY_HEADERS

    def reset(self):
        with self.lock:
            self.status = {}
            self.logs = []
            self.is_running = False
            self.shared_disk_registry = {}
            self._cancelled_vms.clear()
        self._cancel_event.clear()

    def cancel_all(self):
        self._cancel_event.set()
        self.log("Cancel all requested. No new VM migrations will start.")

    def cancel_vm(self, vm_name: str):
        with self.lock:
            self._cancelled_vms.add(vm_name)
        self.log(f"Cancel requested for VM {vm_name}.")

    def is_vm_cancelled(self, vm_name: str) -> bool:
        if self._cancel_event.is_set():
            return True
        with self.lock:
            return vm_name in self._cancelled_vms

    def log(self, message):
        with self.lock:
            timestamp = time.strftime("%H:%M:%S")
            entry = f"[{timestamp}] {message}"
            self.logs.append(entry)
            print(entry)

    def update_status(self, vm_name, status=None, progress=None, details=None):
        with self.lock:
            if vm_name not in self.status:
                self.status[vm_name] = {"status": "Pending", "progress": 0, "details": ""}
            if status:
                self.status[vm_name]["status"] = status
            if progress is not None:
                self.status[vm_name]["progress"] = progress
            if details is not None:
                self.status[vm_name]["details"] = details

    @staticmethod
    def normalize_row(row):
        normalized = {}
        for key, value in row.items():
            if key is None:
                continue
            normalized_key = key.strip().upper().replace(" ", "_")
            normalized[normalized_key] = (value or "").strip()
        return normalized

    @staticmethod
    def parse_tags(tag_string):
        if not tag_string:
            return {}
        try:
            return json.loads(tag_string)
        except json.JSONDecodeError:
            return {}

    @staticmethod
    def serialize_tags(tags):
        return json.dumps(tags or {}, separators=(",", ":"))

    @staticmethod
    def serialize_data_disk_skus(vm):
        sku_map = {}
        for disk in vm.storage_profile.data_disks or []:
            if disk.managed_disk and getattr(disk.managed_disk, "id", None):
                sku = getattr(disk.managed_disk, "storage_account_type", None)
                if sku:
                    sku_map[str(disk.lun)] = sku
        return json.dumps(sku_map, separators=(",", ":")) if sku_map else "{}"

    @staticmethod
    def parse_data_disk_sku_overrides(value):
        if not value:
            return {}
        try:
            data = json.loads(value)
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items() if v}
            return {}
        except Exception:
            return {}

    @staticmethod
    def parse_zone_value(value):
        if not value:
            return None
        zone_parts = [part.strip() for part in str(value).replace(",", " ").split() if part.strip()]
        return zone_parts or None

    @staticmethod
    def get_disk_details_from_id(disk_id):
        parts = disk_id.split("/")
        lowered = [part.lower() for part in parts]
        try:
            rg = parts[lowered.index("resourcegroups") + 1]
            disk_name = parts[lowered.index("disks") + 1]
            return rg, disk_name
        except (ValueError, IndexError):
            return None, None

    @staticmethod
    def normalize_resource_id(resource_id):
        return (resource_id or "").strip().lower()

    @staticmethod
    def build_target_nsg_name(target_vm_name):
        return f"{target_vm_name}-nsg"[:80]

    def get_source_disk(self, disk_id):
        disk_rg, disk_name = self.get_disk_details_from_id(disk_id)
        if not disk_rg or not disk_name:
            return None
        try:
            return self.source_compute_client.disks.get(disk_rg, disk_name)
        except Exception as exc:
            self.log(f"Could not read source disk metadata for {disk_id}: {exc}")
            return None

    @staticmethod
    def get_disk_overrides(source_disk, include_max_shares=False):
        if not source_disk:
            return {}
        overrides = {}
        sku_name = getattr(getattr(source_disk, "sku", None), "name", None)
        if sku_name:
            overrides["sku_name"] = sku_name
        if include_max_shares:
            max_shares = getattr(source_disk, "max_shares", None)
            if max_shares:
                overrides["max_shares"] = max_shares
        disk_iops = getattr(source_disk, "disk_iops_read_write", None)
        if disk_iops is not None:
            overrides["disk_iops_read_write"] = disk_iops
        disk_mbps = getattr(source_disk, "disk_mbps_read_write", None)
        if disk_mbps is not None:
            overrides["disk_mbps_read_write"] = disk_mbps
        logical_sector_size = getattr(source_disk, "logical_sector_size", None)
        if logical_sector_size is not None:
            overrides["logical_sector_size"] = logical_sector_size
        return overrides

    def should_use_direct_disk_copy(self, source_disk):
        if not source_disk:
            return False
        sku_name = str(getattr(getattr(source_disk, "sku", None), "name", "")).lower()
        return sku_name == "premiumv2_lrs" and self.source_sub != self.target_sub

    def get_cross_sub_premiumv2_disks(self, source_vm):
        if self.source_sub == self.target_sub:
            return []
        unsupported = []
        os_disk_id = getattr(getattr(source_vm.storage_profile.os_disk, "managed_disk", None), "id", None)
        if os_disk_id:
            os_disk = self.get_source_disk(os_disk_id)
            os_sku = str(getattr(getattr(os_disk, "sku", None), "name", "")).lower()
            if os_sku == "premiumv2_lrs":
                unsupported.append(f"OS:{getattr(source_vm.storage_profile.os_disk, 'name', 'os-disk')}")

        for data_disk in source_vm.storage_profile.data_disks or []:
            disk_id = getattr(getattr(data_disk, "managed_disk", None), "id", None)
            if not disk_id:
                continue
            src_disk = self.get_source_disk(disk_id)
            sku = str(getattr(getattr(src_disk, "sku", None), "name", "")).lower()
            if sku == "premiumv2_lrs":
                data_name = getattr(data_disk, "name", None) or f"lun-{getattr(data_disk, 'lun', '?')}"
                unsupported.append(f"DATA:{data_name}")
        return unsupported

    @staticmethod
    def parse_resource_id(resource_id):
        parts = resource_id.split("/")
        lowered = [part.lower() for part in parts]
        parsed = {
            "resource_group": parts[lowered.index("resourcegroups") + 1],
            "name": parts[-1],
        }
        if "subscriptions" in lowered:
            parsed["subscription"] = parts[lowered.index("subscriptions") + 1]
        return parsed

    def ensure_target_resource_group(self, resource_group_name, location):
        exists = self.target_resource_client.resource_groups.check_existence(resource_group_name)
        if exists:
            self.log(f"Resource group {resource_group_name} already exists in target subscription. Reusing it.")
            return
        self.log(f"Creating target resource group {resource_group_name} in {location}.")
        self.target_resource_client.resource_groups.create_or_update(
            resource_group_name, {"location": location}
        )

    def get_source_vm(self, resource_group, vm_name):
        return self.source_compute_client.virtual_machines.get(resource_group, vm_name, expand="instanceView")

    def get_vm_data_disks(self, vm_name, resource_group):
        vm = self.get_source_vm(resource_group, vm_name)
        disks = []
        for disk in vm.storage_profile.data_disks or []:
            if disk.managed_disk and disk.managed_disk.id:
                disks.append({"id": disk.managed_disk.id, "lun": disk.lun, "name": disk.name})
        return disks

    def get_vm_zones(self, vm_name, resource_group):
        vm = self.get_source_vm(resource_group, vm_name)
        return list(vm.zones) if vm.zones else None

    def is_security_trusted(self, vm_name, resource_group):
        vm = self.get_source_vm(resource_group, vm_name)
        security_type = getattr(getattr(vm, "security_profile", None), "security_type", None)
        return (security_type or "").lower() == "trustedlaunch"

    def get_nic_id_for_vm(self, vm_name, resource_group):
        vm = self.get_source_vm(resource_group, vm_name)
        nic_refs = vm.network_profile.network_interfaces or []
        return nic_refs[0].id if nic_refs else None

    def get_source_network_details(self, vm_name, resource_group):
        nic_id = self.get_nic_id_for_vm(vm_name, resource_group)
        if not nic_id:
            raise RuntimeError(f"No NIC found for VM {vm_name}.")

        nic_ref = self.parse_resource_id(nic_id)
        source_nic = self.source_network_client.network_interfaces.get(
            nic_ref["resource_group"], nic_ref["name"]
        )
        ip_config = source_nic.ip_configurations[0]
        subnet_id = ip_config.subnet.id
        subnet_ref = self.parse_resource_id(subnet_id)
        source_subnet = self.source_network_client.subnets.get(
            subnet_ref["resource_group"], subnet_id.split("/")[-3], subnet_ref["name"]
        )
        vnet_name = subnet_id.split("/")[-3]
        vnet_rg = subnet_ref["resource_group"]
        source_vnet = self.source_network_client.virtual_networks.get(vnet_rg, vnet_name)

        public_ip = ""
        if ip_config.public_ip_address and ip_config.public_ip_address.id:
            pip_ref = self.parse_resource_id(ip_config.public_ip_address.id)
            pip = self.source_network_client.public_ip_addresses.get(
                pip_ref["resource_group"], pip_ref["name"]
            )
            public_ip = pip.ip_address or pip.name or "requested"

        return {
            "vnet_name": source_vnet.name,
            "vnet_rg": vnet_rg,
            "subnet_name": source_subnet.name,
            "private_ip_address": ip_config.private_ip_address or "",
            "public_ip_address": public_ip,
            "vnet_location": source_vnet.location,
        }

    def generate_inventory_from_source(self, progress_callback=None, sort_rows=True, resource_group_filter=None):
        rows = []

        # Fetch VMs, NICs, and Public IPs in parallel — one list call per resource type.
        # This replaces ~6 serial get() calls per VM with ~3 parallel list_all() calls total,
        # reducing API round-trips for 400 VMs from ~2,400 to ~3.
        with ThreadPoolExecutor(max_workers=3) as executor:
            vms_future = executor.submit(lambda: list(self.source_compute_client.virtual_machines.list_all()))
            nics_future = executor.submit(lambda: list(self.source_network_client.network_interfaces.list_all()))
            pips_future = executor.submit(lambda: list(self.source_network_client.public_ip_addresses.list_all()))
            vms = vms_future.result()
            nics = nics_future.result()
            pips = pips_future.result()

        if resource_group_filter:
            wanted_rg = resource_group_filter.strip().lower()
            vms = [
                vm for vm in vms
                if self.parse_resource_id(vm.id).get("resource_group", "").lower() == wanted_rg
            ]

        nic_map = {nic.id.lower(): nic for nic in nics if getattr(nic, "id", None)}
        pip_map = {pip.id.lower(): pip for pip in pips if getattr(pip, "id", None)}

        total = len(vms)
        for index, vm in enumerate(vms, start=1):
            vm_id_parts = self.parse_resource_id(vm.id)
            vm_name = vm.name
            resource_group = vm_id_parts["resource_group"]
            network = self._extract_network_from_maps(vm, nic_map, pip_map)
            row = {
                "NAME": vm_name,
                "TARGET_VM_NAME": "",
                "RESOURCE_GROUP": resource_group,
                "LOCATION": vm.location,
                "OPERATING_SYSTEM": getattr(vm.storage_profile.os_disk, "os_type", "") or "",
                "SIZE": getattr(getattr(vm.hardware_profile, "vm_size", None), "value", None)
                or getattr(vm.hardware_profile, "vm_size", "")
                or "",
                "OS_DISK_SKU": (
                    getattr(getattr(vm.storage_profile.os_disk, "managed_disk", None), "storage_account_type", "")
                    or ""
                ),
                "DATA_DISK_SKUS": self.serialize_data_disk_skus(vm),
                "VIRTUAL_NETWORK": network["vnet_name"],
                "VNET_RG": network["vnet_rg"],
                "TARGET_VIRTUAL_NETWORK": "",
                "TARGET_VNET_RG": "",
                "TARGET_RESOURCE_GROUP": "",
                "TARGET_SIZE": "",
                "SUBNET": network["subnet_name"],
                "TARGET_SUBNET": "",
                "PRIVATE_IP_ADDRESS": network["private_ip_address"],
                "TARGET_PRIVATE_IP_ADDRESS": "",
                "PUBLIC_IP_ADDRESS": network["public_ip_address"],
                "TARGET_PUBLIC_IP_ADDRESS": "",
                "TARGET_PUBLIC_IP_ENABLED": "",
                "AVAILABILITY_ZONE": ",".join(vm.zones or []),
                "TARGET_AVAILABILITY_ZONE": "",
                "TAGS": self.serialize_tags(vm.tags),
                "TARGET_TAGS": "",
            }
            rows.append(row)
            if progress_callback:
                progress_callback(row, index, total)
        if sort_rows:
            rows.sort(key=lambda item: (item["RESOURCE_GROUP"], item["NAME"]))
        return rows

    def _extract_network_from_maps(self, vm, nic_map, pip_map):
        empty = {
            "vnet_name": "",
            "vnet_rg": "",
            "subnet_name": "",
            "private_ip_address": "",
            "public_ip_address": "",
            "vnet_location": "",
        }
        nic_refs = (vm.network_profile.network_interfaces if vm.network_profile else None) or []
        if not nic_refs:
            return empty
        nic_id = nic_refs[0].id or ""
        nic = nic_map.get(nic_id.lower())
        if not nic:
            # NIC not in this subscription's list (rare — cross-subscription NIC). Fall back to a single get().
            try:
                nic_ref = self.parse_resource_id(nic_id)
                nic = self.source_network_client.network_interfaces.get(nic_ref["resource_group"], nic_ref["name"])
            except Exception:
                return empty
        if not nic.ip_configurations:
            return empty

        ip_config = nic.ip_configurations[0]
        subnet_id = ip_config.subnet.id if ip_config.subnet else ""
        parts = subnet_id.split("/")
        lowered = [p.lower() for p in parts]
        vnet_name = ""
        vnet_rg = ""
        subnet_name = ""
        try:
            vnet_rg = parts[lowered.index("resourcegroups") + 1]
            vnet_name = parts[lowered.index("virtualnetworks") + 1]
            subnet_name = parts[lowered.index("subnets") + 1]
        except (ValueError, IndexError):
            pass

        public_ip = ""
        if ip_config.public_ip_address and ip_config.public_ip_address.id:
            pip = pip_map.get(ip_config.public_ip_address.id.lower())
            if pip:
                public_ip = pip.ip_address or pip.name or "requested"

        return {
            "vnet_name": vnet_name,
            "vnet_rg": vnet_rg,
            "subnet_name": subnet_name,
            "private_ip_address": ip_config.private_ip_address or "",
            "public_ip_address": public_ip,
            "vnet_location": "",
        }

    def create_snapshot(self, snapshot_name, source_disk_id, target_rg, location):
        try:
            self.target_compute_client.snapshots.get(target_rg, snapshot_name)
            self.log(f"Snapshot {snapshot_name} already exists in {target_rg}. Reusing it.")
            return snapshot_name
        except Exception:
            pass
        source_disk = self.get_source_disk(source_disk_id)
        source_sku = getattr(getattr(source_disk, "sku", None), "name", None)
        use_incremental = str(source_sku or "").lower() == "premiumv2_lrs"
        self.log(f"Creating snapshot {snapshot_name}.")
        snapshot = Snapshot(
            location=location,
            creation_data=CreationData(
                create_option=DiskCreateOption.copy,
                source_resource_id=source_disk_id,
            ),
            incremental=use_incremental,
        )
        if use_incremental:
            self.log(f"Using incremental snapshot for {snapshot_name} because source disk SKU is PremiumV2_LRS.")
        self.target_compute_client.snapshots.begin_create_or_update(
            target_rg, snapshot_name, snapshot
        ).result()
        return snapshot_name

    def create_disk_from_source_id(
        self,
        disk_name,
        source_resource_id,
        target_rg,
        location,
        zone=None,
        max_shares=None,
        sku_name=None,
        disk_iops_read_write=None,
        disk_mbps_read_write=None,
        logical_sector_size=None,
    ):
        try:
            disk = self.target_compute_client.disks.get(target_rg, disk_name)
            self.log(f"Disk {disk_name} already exists in {target_rg}. Reusing it.")
            return disk
        except Exception:
            pass

        disk_payload = {
            "location": location,
            "creation_data": CreationData(
                create_option=DiskCreateOption.copy,
                source_resource_id=source_resource_id,
            ),
        }
        if zone:
            disk_payload["zones"] = zone
        if max_shares:
            disk_payload["max_shares"] = max_shares
        if sku_name:
            disk_payload["sku"] = DiskSku(name=sku_name)
        if disk_iops_read_write is not None:
            disk_payload["disk_iops_read_write"] = disk_iops_read_write
        if disk_mbps_read_write is not None:
            disk_payload["disk_mbps_read_write"] = disk_mbps_read_write
        if logical_sector_size is not None:
            disk_payload["logical_sector_size"] = logical_sector_size

        return self.target_compute_client.disks.begin_create_or_update(
            target_rg, disk_name, disk_payload
        ).result()

    def ensure_vnet_and_subnet(
        self,
        source_vnet_rg,
        vnet_name,
        subnet_name,
        target_rg,
        location,
        target_vnet_name=None,
        target_vnet_rg=None,
        target_subnet_name=None,
    ):
        self.ensure_target_resource_group(target_rg, location)
        source_vnet = self.source_network_client.virtual_networks.get(source_vnet_rg, vnet_name)
        source_subnet = self.source_network_client.subnets.get(source_vnet_rg, vnet_name, subnet_name)

        self.log(f"Checking VNet {vnet_name} and subnet {subnet_name} in {target_rg}.")
        # If caller specified a target VNet name/rg, prefer that; otherwise use source name
        desired_vnet_name = target_vnet_name or vnet_name
        desired_vnet_rg = target_vnet_rg or target_rg
        desired_subnet_name = target_subnet_name or subnet_name

        try:
            target_vnet = self.target_network_client.virtual_networks.get(desired_vnet_rg, desired_vnet_name)
            self.log(f"VNet {desired_vnet_name} already exists in {desired_vnet_rg}. Reusing it.")
        except Exception:
            self.log(f"VNet {desired_vnet_name} does not exist in {desired_vnet_rg}. Creating it from source configuration.")
            vnet_payload = VirtualNetwork(
                location=source_vnet.location,
                address_space=AddressSpace(address_prefixes=source_vnet.address_space.address_prefixes),
                tags=source_vnet.tags,
                subnets=[
                    Subnet(
                        name=subnet.name,
                        address_prefix=subnet.address_prefix,
                        address_prefixes=subnet.address_prefixes,
                    )
                    for subnet in source_vnet.subnets or []
                ],
            )
            target_vnet = self.target_network_client.virtual_networks.begin_create_or_update(
                desired_vnet_rg, desired_vnet_name, vnet_payload
            ).result()

        subnet_names = {subnet.name.lower() for subnet in target_vnet.subnets or []}
        if desired_subnet_name.lower() not in subnet_names:
            self.log(f"Subnet {desired_subnet_name} does not exist in VNet {desired_vnet_name}. Creating it.")
            subnet_payload = Subnet(
                address_prefix=source_subnet.address_prefix,
                address_prefixes=source_subnet.address_prefixes,
            )
            self.target_network_client.subnets.begin_create_or_update(
                desired_vnet_rg, desired_vnet_name, desired_subnet_name, subnet_payload
            ).result()
        else:
            self.log(f"Subnet {desired_subnet_name} already exists in VNet {desired_vnet_name}. Reusing it.")

    def clone_nsg(self, source_vm_name, target_vm_name, source_rg, target_rg, location):
        try:
            self.log(f"Cloning NSG for source VM {source_vm_name}.")
            nic_id = self.get_nic_id_for_vm(source_vm_name, source_rg)
            if not nic_id:
                self.log(f"No NIC found for {source_vm_name}.")
                return None

            nic_ref = self.parse_resource_id(nic_id)
            source_nic = self.source_network_client.network_interfaces.get(
                nic_ref["resource_group"], nic_ref["name"]
            )
            if not source_nic.network_security_group:
                self.log(f"No NSG attached to {source_vm_name}.")
                return None

            nsg_ref = self.parse_resource_id(source_nic.network_security_group.id)
            source_nsg = self.source_network_client.network_security_groups.get(
                nsg_ref["resource_group"], nsg_ref["name"]
            )
            target_nsg_name = self.build_target_nsg_name(target_vm_name)
            try:
                self.target_network_client.network_security_groups.get(target_rg, target_nsg_name)
                self.log(f"NSG {target_nsg_name} already exists in {target_rg}. Reusing it.")
                return target_nsg_name
            except Exception:
                pass

            new_rules = []
            for rule in source_nsg.security_rules or []:
                new_rules.append(
                    SecurityRule(
                        name=rule.name,
                        protocol=rule.protocol,
                        source_port_range=rule.source_port_range,
                        source_port_ranges=rule.source_port_ranges,
                        destination_port_range=rule.destination_port_range,
                        destination_port_ranges=rule.destination_port_ranges,
                        source_address_prefix=rule.source_address_prefix,
                        source_address_prefixes=rule.source_address_prefixes,
                        destination_address_prefix=rule.destination_address_prefix,
                        destination_address_prefixes=rule.destination_address_prefixes,
                        source_application_security_groups=rule.source_application_security_groups,
                        destination_application_security_groups=rule.destination_application_security_groups,
                        access=rule.access,
                        priority=rule.priority,
                        direction=rule.direction,
                        description=rule.description,
                    )
                )

            self.target_network_client.network_security_groups.begin_create_or_update(
                target_rg,
                target_nsg_name,
                NetworkSecurityGroup(location=location, tags=source_nsg.tags, security_rules=new_rules),
            ).result()
            self.log(f"Created target NSG {target_nsg_name} for target VM {target_vm_name}.")
            return target_nsg_name
        except Exception as exc:
            self.log(f"Failed to clone NSG for {source_vm_name}: {exc}")
            return None

    def create_nic(
        self,
        vm_name,
        vnet_name,
        subnet_name,
        private_ip,
        location,
        nic_rg,
        vnet_rg,
        nsg_name,
        create_public_ip,
    ):
        nic_name = f"{vm_name}-nic"
        try:
            self.target_network_client.network_interfaces.get(nic_rg, nic_name)
            self.log(f"NIC {nic_name} already exists in {nic_rg}. Reusing it.")
            return nic_name
        except Exception:
            pass
        self.log(f"Creating NIC {nic_name}.")

        vnet = self.target_network_client.virtual_networks.get(vnet_rg, vnet_name)
        subnet_id = next(
            (subnet.id for subnet in vnet.subnets if subnet.name.lower() == subnet_name.lower()),
            None,
        )
        if not subnet_id:
            raise RuntimeError(f"Subnet '{subnet_name}' was not found in VNet '{vnet_name}'.")

        public_ip = None
        if create_public_ip:
            pip_name = f"{vm_name}-pip"
            try:
                public_ip = self.target_network_client.public_ip_addresses.get(nic_rg, pip_name)
                self.log(f"Public IP {pip_name} already exists in {nic_rg}. Reusing it.")
            except Exception:
                self.log(f"Creating public IP {pip_name}.")
                public_ip = self.target_network_client.public_ip_addresses.begin_create_or_update(
                    nic_rg,
                    pip_name,
                    PublicIPAddress(
                        location=location,
                        sku=PublicIPAddressSku(name="Standard"),
                        public_ip_allocation_method="Static",
                    ),
                ).result()

        nsg_ref = None
        if nsg_name:
            nsg_ref = NetworkSecurityGroup(
                id=(
                    f"/subscriptions/{self.target_sub}/resourceGroups/{nic_rg}"
                    f"/providers/Microsoft.Network/networkSecurityGroups/{nsg_name}"
                )
            )

        ip_config = NetworkInterfaceIPConfiguration(
            name="ipconfig1",
            private_ip_address=private_ip or None,
            private_ip_allocation_method="Static" if private_ip else "Dynamic",
            subnet=Subnet(id=subnet_id),
            public_ip_address=public_ip,
        )
        nic_payload = NetworkInterface(
            location=location,
            enable_accelerated_networking=True,
            ip_configurations=[ip_config],
            network_security_group=nsg_ref,
        )

        try:
            result = self.target_network_client.network_interfaces.begin_create_or_update(
                nic_rg, nic_name, nic_payload
            ).result()
            return result.name
        except HttpResponseError as exc:
            if "AcceleratedNetworkingNotSupported" not in str(exc):
                raise
            self.log(f"Accelerated networking not supported for {vm_name}. Retrying without it.")
            nic_payload.enable_accelerated_networking = False
            result = self.target_network_client.network_interfaces.begin_create_or_update(
                nic_rg, nic_name, nic_payload
            ).result()
            return result.name

    def create_disk_from_snapshot(
        self,
        disk_name,
        snapshot_name,
        target_rg,
        location,
        zone=None,
        max_shares=None,
        sku_name=None,
        disk_iops_read_write=None,
        disk_mbps_read_write=None,
        logical_sector_size=None,
    ):
        snapshot_id = (
            f"/subscriptions/{self.target_sub}/resourceGroups/{target_rg}"
            f"/providers/Microsoft.Compute/snapshots/{snapshot_name}"
        )
        return self.create_disk_from_source_id(
            disk_name=disk_name,
            source_resource_id=snapshot_id,
            target_rg=target_rg,
            location=location,
            zone=zone,
            max_shares=max_shares,
            sku_name=sku_name,
            disk_iops_read_write=disk_iops_read_write,
            disk_mbps_read_write=disk_mbps_read_write,
            logical_sector_size=logical_sector_size,
        )

    def target_vm_exists(self, target_rg, vm_name):
        try:
            self.target_compute_client.virtual_machines.get(target_rg, vm_name)
            return True
        except Exception:
            return False

    def precreate_shared_disks(self, vm_rows):
        self.shared_disk_registry = {}
        disk_usage = {}
        disk_zone_map = {}

        for row in vm_rows:
            vm_name = row["NAME"]
            source_rg = row["RESOURCE_GROUP"]
            try:
                zone = tuple(self.get_vm_zones(vm_name, source_rg) or [])
                for disk in self.get_vm_data_disks(vm_name, source_rg):
                    disk_key = self.normalize_resource_id(disk["id"])
                    disk_usage.setdefault(disk_key, []).append(vm_name)
                    disk_zone_map.setdefault(disk_key, set()).add(zone)
            except Exception as exc:
                self.log(f"Skipping shared-disk precheck for source VM {vm_name}: {exc}")

        for disk_key, users in disk_usage.items():
            if len(users) <= 1:
                continue

            zone_sets = {zones for zones in disk_zone_map[disk_key] if zones}
            if len(zone_sets) > 1:
                raise RuntimeError(
                    f"Shared disk {disk_key} is attached to VMs in different availability zones."
                )

            disk_id = disk_key
            source_disk_rg, source_disk_name = self.get_disk_details_from_id(disk_id)
            if not source_disk_rg or not source_disk_name:
                raise RuntimeError(f"Could not parse shared disk ID: {disk_id}")

            source_disk = self.source_compute_client.disks.get(source_disk_rg, source_disk_name)
            zone = list(next(iter(zone_sets))) if zone_sets else None
            snapshot_name = f"{source_disk_name}-shared-snapshot"

            self.ensure_target_resource_group(source_disk_rg, source_disk.location)
            disk_overrides = self.get_disk_overrides(source_disk, include_max_shares=True)
            if self.should_use_direct_disk_copy(source_disk):
                self.log(
                    f"Using direct disk copy for shared disk {source_disk_name} because "
                    "cross-subscription incremental snapshots are not supported for PremiumV2_LRS."
                )
                target_disk = self.create_disk_from_source_id(
                    disk_name=source_disk_name,
                    source_resource_id=disk_id,
                    target_rg=source_disk_rg,
                    location=source_disk.location,
                    zone=zone,
                    **disk_overrides,
                )
            else:
                self.create_snapshot(snapshot_name, disk_id, source_disk_rg, source_disk.location)
                target_disk = self.create_disk_from_snapshot(
                    disk_name=source_disk_name,
                    snapshot_name=snapshot_name,
                    target_rg=source_disk_rg,
                    location=source_disk.location,
                    zone=zone,
                    **disk_overrides,
                )
            self.shared_disk_registry[disk_key] = target_disk.id
            self.log(f"Shared disk {source_disk_name} registered for {len(users)} VM(s).")

    def process_data_disks(self, source_vm_name, target_vm_name, source_rg, target_rg, location, zone, data_disk_sku_overrides):
        attached = []
        for disk in self.get_vm_data_disks(source_vm_name, source_rg):
            disk_key = self.normalize_resource_id(disk["id"])
            if disk_key in self.shared_disk_registry:
                self.log(
                    f"Attaching shared disk for source VM {source_vm_name}, "
                    f"LUN {disk['lun']} from registry."
                )
                attached.append(
                    DataDisk(
                        lun=disk["lun"],
                        create_option=DiskCreateOption.attach,
                        managed_disk=ManagedDiskParameters(id=self.shared_disk_registry[disk_key]),
                    )
                )
                continue

            snapshot_name = f"{target_vm_name}-data-lun{disk['lun']}-snapshot"
            disk_name = f"{target_vm_name}-datadisk-lun{disk['lun']}"
            source_disk = self.get_source_disk(disk["id"])
            disk_overrides = self.get_disk_overrides(source_disk)
            override_sku = data_disk_sku_overrides.get(str(disk["lun"]))
            if override_sku:
                disk_overrides["sku_name"] = override_sku
            if self.should_use_direct_disk_copy(source_disk):
                self.log(
                    f"Using direct disk copy for data disk LUN {disk['lun']} on {source_vm_name} because "
                    "cross-subscription incremental snapshots are not supported for PremiumV2_LRS."
                )
                target_disk = self.create_disk_from_source_id(
                    disk_name=disk_name,
                    source_resource_id=disk["id"],
                    target_rg=target_rg,
                    location=location,
                    zone=zone,
                    **disk_overrides,
                )
            else:
                self.create_snapshot(snapshot_name, disk["id"], target_rg, location)
                target_disk = self.create_disk_from_snapshot(
                    disk_name=disk_name,
                    snapshot_name=snapshot_name,
                    target_rg=target_rg,
                    location=location,
                    zone=zone,
                    **disk_overrides,
                )
            attached.append(
                DataDisk(
                    lun=disk["lun"],
                    create_option=DiskCreateOption.attach,
                    managed_disk=ManagedDiskParameters(id=target_disk.id),
                )
            )
        return attached

    def delete_target_snapshots_for_rows(self, vm_rows, completed_only=True):
        deleted = []
        missing = []
        failed = []
        completed_names = {
            name for name, state in self.status.items()
            if state.get("status") == "Completed"
        }
        target_snapshots = {}
        shared_disk_usage = {}

        for row in vm_rows:
            source_vm_name = row["NAME"]
            if completed_only and source_vm_name not in completed_names:
                continue

            source_rg = row["RESOURCE_GROUP"]
            target_vm_name = (row.get("TARGET_VM_NAME") or "").strip() or source_vm_name
            target_rg = (row.get("TARGET_RESOURCE_GROUP") or "").strip() or source_rg
            target_snapshots[(target_rg, f"{target_vm_name}-os-snapshot")] = source_vm_name

            try:
                for disk in self.get_vm_data_disks(source_vm_name, source_rg):
                    disk_key = self.normalize_resource_id(disk["id"])
                    shared_disk_usage.setdefault(disk_key, []).append((source_vm_name, disk))
                    target_snapshots[(target_rg, f"{target_vm_name}-data-lun{disk['lun']}-snapshot")] = source_vm_name
            except Exception as exc:
                failed.append({
                    "vm": source_vm_name,
                    "snapshot": "data disk discovery",
                    "error": str(exc),
                })

        for disk_key, users in shared_disk_usage.items():
            completed_users = [item for item in users if item[0] in completed_names]
            if len(completed_users) <= 1:
                continue
            source_disk_rg, source_disk_name = self.get_disk_details_from_id(disk_key)
            if source_disk_rg and source_disk_name:
                target_snapshots[(source_disk_rg, f"{source_disk_name}-shared-snapshot")] = ", ".join(
                    sorted({vm_name for vm_name, _ in completed_users})
                )

        for (target_rg, snapshot_name), vm_name in sorted(target_snapshots.items()):
            try:
                self.target_compute_client.snapshots.get(target_rg, snapshot_name)
                self.target_compute_client.snapshots.begin_delete(target_rg, snapshot_name).result()
                deleted.append({"resource_group": target_rg, "snapshot": snapshot_name, "vm": vm_name})
                self.log(f"Deleted target snapshot {snapshot_name} in {target_rg}.")
            except HttpResponseError as exc:
                if exc.status_code == 404:
                    missing.append({"resource_group": target_rg, "snapshot": snapshot_name, "vm": vm_name})
                else:
                    failed.append({
                        "resource_group": target_rg,
                        "snapshot": snapshot_name,
                        "vm": vm_name,
                        "error": str(exc),
                    })
            except Exception as exc:
                failed.append({
                    "resource_group": target_rg,
                    "snapshot": snapshot_name,
                    "vm": vm_name,
                    "error": str(exc),
                })

        return {"deleted": deleted, "missing": missing, "failed": failed}

    def arm_request(self, method, url, payload=None, credential=None, timeout=120):
        token_credential = credential or self.target_credential
        token = token_credential.get_token(ARM_SCOPE).token
        data = None
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read().decode("utf-8")
                return response.status, response.headers, json.loads(body) if body else {}
        except urllib.error.HTTPError as exc:
            error_body = ""
            try:
                error_body = exc.read().decode("utf-8")
            except Exception:
                pass
            raise RuntimeError(f"HTTP Error {exc.code} ({exc.reason}): {error_body or '<empty>'}") from exc

    def wait_with_heartbeat(self, poller, vm_name=None, status_prefix=None):
        if not (vm_name and status_prefix):
            return poller.result()
        start = time.time()
        while not poller.done():
            poller.wait(timeout=10)
            elapsed = int(time.time() - start)
            self.update_status(vm_name, details=f"{status_prefix} — {elapsed}s elapsed")
        return poller.result()

    def wait_for_arm_operation(self, headers, credential=None, vm_name=None, status_prefix=None, check_done=None):
        operation_url = headers.get("Azure-AsyncOperation") or headers.get("Location")
        if not operation_url:
            return
        start = time.time()
        deadline = start + 1800
        while time.time() < deadline:
            time.sleep(10)
            if check_done and check_done():
                return
            _, _, payload = self.arm_request("GET", operation_url, credential=credential, timeout=60)
            status = str(payload.get("status", "")).lower()
            if vm_name and status_prefix:
                elapsed = int(time.time() - start)
                self.update_status(
                    vm_name,
                    details=f"{status_prefix} — {elapsed}s elapsed (Azure: {status or 'pending'})",
                )
            if status in {"succeeded", "success"}:
                return
            if status in {"failed", "canceled", "cancelled"}:
                raise RuntimeError(f"Azure resource move failed: {payload}")
        raise TimeoutError("Timed out waiting for Azure resource move to finish.")

    def move_public_ip_resource_to_target_rg(self, public_ip_id, target_rg, vm_name=None):
        pip_ref = self.parse_resource_id(public_ip_id)
        source_subscription = pip_ref.get("subscription") or self.source_sub
        if source_subscription.lower() == self.target_sub.lower() and pip_ref["resource_group"].lower() == target_rg.lower():
            return public_ip_id

        moved_public_ip_id = (
            f"/subscriptions/{self.target_sub}/resourceGroups/{target_rg}"
            f"/providers/Microsoft.Network/publicIPAddresses/{pip_ref['name']}"
        )
        move_url = (
            f"https://management.azure.com/subscriptions/{source_subscription}"
            f"/resourceGroups/{pip_ref['resource_group']}/moveResources?api-version=2021-04-01"
        )
        target_resource_group_id = f"/subscriptions/{self.target_sub}/resourceGroups/{target_rg}"
        payload = {
            "resources": [public_ip_id],
            "targetResourceGroup": target_resource_group_id,
        }
        self.log(f"Moving Public IP resource {pip_ref['name']} to target resource group {target_rg}.")
        _, headers, _ = self.arm_request("POST", move_url, payload=payload, credential=self.source_credential, timeout=120)

        def moved_pip_ready():
            try:
                moved = self.target_network_client.public_ip_addresses.get(target_rg, pip_ref["name"])
                return str(getattr(moved, "provisioning_state", "")).lower() == "succeeded"
            except Exception:
                return False

        self.wait_for_arm_operation(
            headers,
            credential=self.source_credential,
            vm_name=vm_name,
            status_prefix=f"Moving Public IP {pip_ref['name']}",
            check_done=moved_pip_ready,
        )
        return moved_public_ip_id

    def move_public_ip_to_target_for_rows(self, vm_rows, source_vm_filter=None, completed_only=True):
        moved = []
        skipped = []
        failed = []
        completed_names = {
            name for name, state in self.status.items()
            if state.get("status") == "Completed"
        }

        candidates = []  # PIPs that need to be moved (detach + maybe move + attach)
        for row in vm_rows:
            source_vm_name = row["NAME"]
            if source_vm_filter and source_vm_name != source_vm_filter:
                continue
            if completed_only and source_vm_name not in completed_names:
                skipped.append({"vm": source_vm_name, "reason": "Migration is not completed."})
                continue

            source_rg = row["RESOURCE_GROUP"]
            target_vm_name = (row.get("TARGET_VM_NAME") or "").strip() or source_vm_name
            target_rg = (row.get("TARGET_RESOURCE_GROUP") or "").strip() or source_rg
            target_nic_name = f"{target_vm_name}-nic"

            try:
                source_vm = self.get_source_vm(source_rg, source_vm_name)
                source_nic_refs = (source_vm.network_profile.network_interfaces if source_vm.network_profile else None) or []
                if not source_nic_refs:
                    skipped.append({"vm": source_vm_name, "reason": "Source VM has no NIC."})
                    continue

                source_nic_ref = self.parse_resource_id(source_nic_refs[0].id)
                source_nic = self.source_network_client.network_interfaces.get(
                    source_nic_ref["resource_group"], source_nic_ref["name"]
                )
                source_ip_config = next(
                    (config for config in source_nic.ip_configurations if config.public_ip_address),
                    None,
                )
                public_ip_id = getattr(getattr(source_ip_config, "public_ip_address", None), "id", None)
                if not public_ip_id:
                    public_ip_value = (row.get("PUBLIC_IP_ADDRESS") or "").strip().lower()
                    for public_ip in self.source_network_client.public_ip_addresses.list_all():
                        if (
                            public_ip_value
                            and (
                                str(public_ip.ip_address or "").lower() == public_ip_value
                                or str(public_ip.name or "").lower() == public_ip_value
                            )
                        ):
                            public_ip_id = public_ip.id
                            self.log(
                                f"Found detached Public IP {public_ip.name} for source VM {source_vm_name} "
                                "from inventory value."
                            )
                            break
                if not public_ip_id:
                    skipped.append({"vm": source_vm_name, "reason": "No source Public IP resource was found."})
                    continue

                target_nic = self.target_network_client.network_interfaces.get(target_rg, target_nic_name)
                if not target_nic.ip_configurations:
                    skipped.append({"vm": source_vm_name, "reason": "Target NIC has no IP configuration."})
                    continue
                target_ip_config = target_nic.ip_configurations[0]
                target_public_ip_id = getattr(getattr(target_ip_config, "public_ip_address", None), "id", None)
                if target_public_ip_id:
                    if target_public_ip_id.lower() == public_ip_id.lower():
                        moved.append({
                            "vm": source_vm_name,
                            "target_vm": target_vm_name,
                            "public_ip_id": public_ip_id,
                            "status": "already_attached",
                        })
                        continue
                    target_pip_name = self.parse_resource_id(target_public_ip_id).get("name", "")
                    failed.append({
                        "vm": source_vm_name,
                        "target_vm": target_vm_name,
                        "error": (
                            f"Target NIC already has Public IP {target_pip_name} attached. "
                            "Source Public IP was not touched."
                        ),
                    })
                    self.log(
                        f"Public IP move aborted for {source_vm_name}: "
                        f"target already has Public IP {target_pip_name}."
                    )
                    continue

                candidates.append({
                    "source_vm_name": source_vm_name,
                    "target_vm_name": target_vm_name,
                    "target_rg": target_rg,
                    "target_nic_name": target_nic_name,
                    "target_nic": target_nic,
                    "target_ip_config": target_ip_config,
                    "source_nic_ref": source_nic_ref,
                    "source_nic": source_nic,
                    "source_ip_config": source_ip_config,
                    "public_ip_id": public_ip_id,
                })
            except Exception as exc:
                self.log(f"Public IP move preflight failed for source VM {source_vm_name}: {exc}")
                failed.append({"vm": source_vm_name, "target_vm": target_vm_name, "error": str(exc)})

        if not candidates:
            return {"moved": moved, "skipped": skipped, "failed": failed}

        max_workers = min(8, len(candidates))

        # Phase 1: detach source PIPs in parallel.
        def _detach(cand):
            try:
                if cand["source_ip_config"] and getattr(cand["source_ip_config"], "public_ip_address", None):
                    cand["source_ip_config"].public_ip_address = None
                    self.log(f"Detaching Public IP from source VM {cand['source_vm_name']}.")
                    poller = self.source_network_client.network_interfaces.begin_create_or_update(
                        cand["source_nic_ref"]["resource_group"], cand["source_nic_ref"]["name"], cand["source_nic"]
                    )
                    self.wait_with_heartbeat(
                        poller,
                        vm_name=cand["source_vm_name"],
                        status_prefix=f"Detaching Public IP from source NIC {cand['source_nic_ref']['name']}",
                    )
                return None
            except Exception as exc:
                return exc

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            detach_errors = list(executor.map(_detach, candidates))

        surviving = []
        for cand, exc in zip(candidates, detach_errors):
            if exc is None:
                surviving.append(cand)
            else:
                failed.append({
                    "vm": cand["source_vm_name"],
                    "target_vm": cand["target_vm_name"],
                    "error": f"Detach failed: {exc}",
                })
                self.log(f"Public IP detach failed for source VM {cand['source_vm_name']}: {exc}")

        # Phase 2: batched cross-sub move, grouped by (source RG, target RG).
        # Same-sub candidates skip this entirely.
        if self.source_sub != self.target_sub and surviving:
            groups = {}
            for cand in surviving:
                pip_ref = self.parse_resource_id(cand["public_ip_id"])
                # Azure RG names are case-insensitive; merge case-variant groups
                # so two PIPs in the same physical RG share one move call.
                key = (pip_ref["resource_group"].lower(), cand["target_rg"].lower())
                groups.setdefault(key, {"src_rg": pip_ref["resource_group"], "tgt_rg": cand["target_rg"], "items": []})["items"].append(cand)

            move_survivors = []
            for key, group_info in groups.items():
                src_rg = group_info["src_rg"]
                tgt_rg = group_info["tgt_rg"]
                group = group_info["items"]
                pip_ids = [c["public_ip_id"] for c in group]
                try:
                    self._batched_move_pips(pip_ids, src_rg, tgt_rg, group)
                    for cand in group:
                        pip_ref = self.parse_resource_id(cand["public_ip_id"])
                        cand["attach_public_ip_id"] = (
                            f"/subscriptions/{self.target_sub}/resourceGroups/{tgt_rg}"
                            f"/providers/Microsoft.Network/publicIPAddresses/{pip_ref['name']}"
                        )
                        move_survivors.append(cand)
                except Exception as exc:
                    self.log(f"Batched Public IP move failed for source RG {src_rg}: {exc}")
                    # Rollback: reattach source PIPs for every VM in this failed group.
                    for cand in group:
                        try:
                            self._reattach_source_pip_with_retry(cand)
                            self.log(f"Reattached Public IP to source VM {cand['source_vm_name']} after batch move failure.")
                        except Exception as rollback_exc:
                            self.log(f"Rollback re-attach failed for source VM {cand['source_vm_name']}: {rollback_exc}")
                        failed.append({
                            "vm": cand["source_vm_name"],
                            "target_vm": cand["target_vm_name"],
                            "error": f"Batched move failed: {exc}",
                        })
            surviving = move_survivors
        else:
            for cand in surviving:
                cand["attach_public_ip_id"] = cand["public_ip_id"]

        # Phase 3: attach to target NICs in parallel, with ResourcesBeingMoved retry.
        def _attach(cand):
            try:
                cand["target_ip_config"].public_ip_address = PublicIPAddress(id=cand["attach_public_ip_id"])
                self.log(f"Attaching source Public IP to target VM {cand['target_vm_name']}.")
                attach_deadline = time.time() + 180
                attach_attempt = 0
                while True:
                    try:
                        poller = self.target_network_client.network_interfaces.begin_create_or_update(
                            cand["target_rg"], cand["target_nic_name"], cand["target_nic"]
                        )
                        self.wait_with_heartbeat(
                            poller,
                            vm_name=cand["source_vm_name"],
                            status_prefix=f"Attaching Public IP to target NIC {cand['target_nic_name']}",
                        )
                        return None
                    except HttpResponseError as attach_exc:
                        if "ResourcesBeingMoved" not in str(attach_exc) or time.time() >= attach_deadline:
                            return attach_exc
                        attach_attempt += 1
                        self.update_status(
                            cand["source_vm_name"],
                            details=f"Target RG still locked by move; retrying attach (attempt {attach_attempt})",
                        )
                        time.sleep(10)
            except Exception as exc:
                return exc

        with ThreadPoolExecutor(max_workers=min(8, max(1, len(surviving)))) as executor:
            attach_errors = list(executor.map(_attach, surviving))

        for cand, exc in zip(surviving, attach_errors):
            if exc is None:
                moved.append({
                    "vm": cand["source_vm_name"],
                    "target_vm": cand["target_vm_name"],
                    "public_ip_id": cand["attach_public_ip_id"],
                    "status": "moved",
                })
                self.log(f"Moved Public IP from source VM {cand['source_vm_name']} to target VM {cand['target_vm_name']}.")
            else:
                # Same-sub rollback: reattach source PIP. Cross-sub rollback isn't safe (PIP already moved).
                if self.source_sub == self.target_sub:
                    try:
                        self._reattach_source_pip_with_retry(cand)
                    except Exception:
                        pass
                self.log(f"Public IP attach failed for source VM {cand['source_vm_name']}: {exc}")
                failed.append({
                    "vm": cand["source_vm_name"],
                    "target_vm": cand["target_vm_name"],
                    "error": str(exc),
                })

        return {"moved": moved, "skipped": skipped, "failed": failed}

    def _reattach_source_pip_with_retry(self, cand):
        deadline = time.time() + 180
        attempt = 0
        last_exc = None
        while time.time() < deadline:
            try:
                cand["source_ip_config"].public_ip_address = PublicIPAddress(id=cand["public_ip_id"])
                self.source_network_client.network_interfaces.begin_create_or_update(
                    cand["source_nic_ref"]["resource_group"],
                    cand["source_nic_ref"]["name"],
                    cand["source_nic"],
                ).result()
                return
            except HttpResponseError as exc:
                last_exc = exc
                if "ResourcesBeingMoved" not in str(exc):
                    raise
                attempt += 1
                self.update_status(
                    cand["source_vm_name"],
                    details=f"Source RG still locked by move; retrying rollback re-attach (attempt {attempt})",
                )
                time.sleep(10)
            except Exception as exc:
                last_exc = exc
                raise
        if last_exc:
            raise last_exc

    def _batched_move_pips(self, public_ip_ids, source_rg, target_rg, candidates):
        if not public_ip_ids:
            return
        move_url = (
            f"https://management.azure.com/subscriptions/{self.source_sub}"
            f"/resourceGroups/{source_rg}/moveResources?api-version=2021-04-01"
        )
        payload = {
            "resources": public_ip_ids,
            "targetResourceGroup": f"/subscriptions/{self.target_sub}/resourceGroups/{target_rg}",
        }
        pip_names = [self.parse_resource_id(pid)["name"] for pid in public_ip_ids]
        self.log(
            f"Batch moving {len(public_ip_ids)} Public IP(s) from {source_rg} to target RG {target_rg}: "
            f"{', '.join(pip_names)}."
        )
        _, headers, _ = self.arm_request(
            "POST", move_url, payload=payload, credential=self.source_credential, timeout=120
        )
        operation_url = headers.get("Azure-AsyncOperation") or headers.get("Location")
        if not operation_url:
            return

        def all_moved():
            try:
                for pid in public_ip_ids:
                    pip_ref = self.parse_resource_id(pid)
                    pip = self.target_network_client.public_ip_addresses.get(target_rg, pip_ref["name"])
                    if str(getattr(pip, "provisioning_state", "")).lower() != "succeeded":
                        return False
                return True
            except Exception:
                return False

        start = time.time()
        deadline = start + 1800
        while time.time() < deadline:
            time.sleep(10)
            if all_moved():
                return
            _, _, payload_resp = self.arm_request(
                "GET", operation_url, credential=self.source_credential, timeout=60
            )
            status = str(payload_resp.get("status", "")).lower()
            elapsed = int(time.time() - start)
            details = (
                f"Batch moving {len(public_ip_ids)} PIPs from {source_rg} "
                f"— {elapsed}s elapsed (Azure: {status or 'pending'})"
            )
            for cand in candidates:
                self.update_status(cand["source_vm_name"], details=details)
            if status in {"succeeded", "success"}:
                return
            if status in {"failed", "canceled", "cancelled"}:
                raise RuntimeError(f"Batched Public IP move failed: {payload_resp}")
        raise TimeoutError("Timed out waiting for batched Public IP move to finish.")

    def create_vm(
        self,
        vm_name,
        location,
        vm_size,
        os_type,
        os_snapshot_name,
        data_disks,
        nic_name,
        target_rg,
        zone,
        is_trusted,
        tags,
        os_disk_overrides,
        plan=None,
    ):
        self.log(f"Provisioning VM {vm_name}.")
        use_direct_os_copy = bool(os_disk_overrides and os_disk_overrides.pop("_use_direct_copy", False))
        os_disk_source_id = os_disk_overrides.pop("_source_disk_id", None) if os_disk_overrides else None
        if use_direct_os_copy and os_disk_source_id:
            self.log(
                f"Using direct disk copy for OS disk of {vm_name} because "
                "cross-subscription incremental snapshots are not supported for PremiumV2_LRS."
            )
            os_disk = self.create_disk_from_source_id(
                disk_name=f"{vm_name}-osdisk",
                source_resource_id=os_disk_source_id,
                target_rg=target_rg,
                location=location,
                zone=zone,
                **(os_disk_overrides or {}),
            )
        else:
            os_disk = self.create_disk_from_snapshot(
                disk_name=f"{vm_name}-osdisk",
                snapshot_name=os_snapshot_name,
                target_rg=target_rg,
                location=location,
                zone=zone,
                **(os_disk_overrides or {}),
            )
        nic_id = (
            f"/subscriptions/{self.target_sub}/resourceGroups/{target_rg}"
            f"/providers/Microsoft.Network/networkInterfaces/{nic_name}"
        )
        vm_payload = {
            "location": location,
            "hardware_profile": HardwareProfile(vm_size=vm_size),
            "storage_profile": StorageProfile(
                os_disk=OSDisk(
                    create_option=DiskCreateOption.attach,
                    managed_disk=ManagedDiskParameters(id=os_disk.id),
                    os_type=os_type,
                    name=os_disk.name,
                ),
                data_disks=data_disks,
            ),
            "network_profile": {"network_interfaces": [NetworkInterfaceReference(id=nic_id)]},
            "diagnostics_profile": {"boot_diagnostics": {"enabled": True}},
            "tags": tags,
        }
        if zone:
            vm_payload["zones"] = zone
        if is_trusted:
            vm_payload["security_profile"] = SecurityProfile(security_type="TrustedLaunch")
        if plan:
            vm_payload["plan"] = Plan(
                name=plan.name,
                product=plan.product,
                publisher=plan.publisher,
                promotion_code=getattr(plan, "promotion_code", None),
            )

        try:
            self.target_compute_client.virtual_machines.begin_create_or_update(
                target_rg, vm_name, vm_payload
            ).result()
        except HttpResponseError as exc:
            if "VMSizeIsNotPermittedToEnableAcceleratedNetworking" not in str(exc):
                raise
            self.log(
                f"VM size {vm_size} does not support accelerated networking. "
                f"Disabling it on NIC {nic_name} and retrying VM creation."
            )
            existing_nic = self.target_network_client.network_interfaces.get(target_rg, nic_name)
            existing_nic.enable_accelerated_networking = False
            self.target_network_client.network_interfaces.begin_create_or_update(
                target_rg, nic_name, existing_nic
            ).result()
            self.target_compute_client.virtual_machines.begin_create_or_update(
                target_rg, vm_name, vm_payload
            ).result()

    def migrate_single_vm(self, row):
        source_vm_name = row["NAME"]
        target_vm_name = (row.get("TARGET_VM_NAME") or "").strip() or source_vm_name
        source_rg = row["RESOURCE_GROUP"]
        target_rg = (row.get("TARGET_RESOURCE_GROUP") or "").strip() or source_rg
        location = row["LOCATION"]
        vm_size = (row.get("TARGET_SIZE") or "").strip() or row["SIZE"]
        os_type = row["OPERATING_SYSTEM"]
        source_vnet_name = row["VIRTUAL_NETWORK"]
        source_vnet_rg = row.get("VNET_RG") or source_rg
        source_subnet_name = row["SUBNET"]
        source_private_ip = row.get("PRIVATE_IP_ADDRESS", "")
        source_public_ip = row.get("PUBLIC_IP_ADDRESS", "")
        source_tags = row.get("TAGS", "")

        target_vnet_name = (row.get("TARGET_VIRTUAL_NETWORK") or "").strip() or source_vnet_name
        target_vnet_rg = (row.get("TARGET_VNET_RG") or "").strip() or target_rg
        target_subnet_input = (row.get("TARGET_SUBNET") or "").strip()
        target_subnet_name = target_subnet_input or source_subnet_name
        target_private_ip_input = (row.get("TARGET_PRIVATE_IP_ADDRESS") or "").strip()
        # If a target subnet override is selected and no target private IP is provided,
        # request dynamic allocation so Azure picks a new IP from that subnet.
        if target_private_ip_input:
            target_private_ip = target_private_ip_input
        elif target_subnet_input:
            target_private_ip = ""
        else:
            target_private_ip = source_private_ip
        target_public_ip_value = (row.get("TARGET_PUBLIC_IP_ADDRESS") or "").strip() or source_public_ip
        target_public_ip_enabled = (row.get("TARGET_PUBLIC_IP_ENABLED") or "").strip().lower()
        target_tags_value = (row.get("TARGET_TAGS") or "").strip() or source_tags

        tags = self.parse_tags(target_tags_value)
        if target_public_ip_enabled in {"yes", "y", "true", "1"}:
            create_public_ip = True
        elif target_public_ip_enabled in {"no", "n", "false", "0"}:
            create_public_ip = False
        else:
            create_public_ip = bool(target_public_ip_value)

        try:
            if self.is_vm_cancelled(source_vm_name):
                self.update_status(source_vm_name, status="Cancelled", progress=100, details="Migration cancelled before it started.")
                self.log(f"Migration cancelled for source VM {source_vm_name}.")
                return

            self.update_status(source_vm_name, status="Preparing", progress=10, details="Checking resource group and network")
            self.ensure_target_resource_group(target_rg, location)

            if self.is_vm_cancelled(source_vm_name):
                self.update_status(source_vm_name, status="Cancelled", progress=100, details="Migration cancelled during Preparing.")
                self.log(f"Migration cancelled for source VM {source_vm_name}.")
                return

            self.ensure_vnet_and_subnet(
                source_vnet_rg,
                source_vnet_name,
                source_subnet_name,
                target_rg,
                location,
                target_vnet_name=target_vnet_name,
                target_vnet_rg=target_vnet_rg,
                target_subnet_name=target_subnet_name,
            )

            if self.is_vm_cancelled(source_vm_name):
                self.update_status(source_vm_name, status="Cancelled", progress=100, details="Migration cancelled during Preparing.")
                self.log(f"Migration cancelled for source VM {source_vm_name}.")
                return

            if self.target_vm_exists(target_rg, target_vm_name):
                message = (
                    f"Target VM {target_vm_name} already exists in resource group {target_rg}. "
                    f"Skipping migration for source VM {source_vm_name}."
                )
                self.update_status(source_vm_name, status="Skipped", progress=100, details="Target VM already exists")
                self.log(message)
                return

            target_zone_input = (row.get("TARGET_AVAILABILITY_ZONE") or "").strip().lower()
            if target_zone_input in {"none", "no", "regional", "-"}:
                zone = None
            else:
                zone = (
                    self.parse_zone_value(row.get("TARGET_AVAILABILITY_ZONE"))
                    or self.get_vm_zones(source_vm_name, source_rg)
                    or self.parse_zone_value(row.get("AVAILABILITY_ZONE"))
                )
            trusted_launch = self.is_security_trusted(source_vm_name, source_rg)
            source_vm = self.get_source_vm(source_rg, source_vm_name)
            vm_plan = source_vm.plan
            if vm_plan:
                self.log(
                    f"Source VM {source_vm_name} was created from a Marketplace image "
                    f"(publisher={vm_plan.publisher}, product={vm_plan.product}, "
                    f"plan={vm_plan.name}). Plan info will be propagated to the target VM."
                )
            unsupported_disks = self.get_cross_sub_premiumv2_disks(source_vm)
            if unsupported_disks:
                details = (
                    "Cross-subscription migration is not supported for Premium SSD v2 disks in this flow. "
                    f"Unsupported disks: {', '.join(unsupported_disks)}"
                )
                self.update_status(source_vm_name, status="Unsupported", progress=100, details=details)
                self.log(f"Skipping source VM {source_vm_name}: {details}")
                return
            os_disk_id = source_vm.storage_profile.os_disk.managed_disk.id
            source_os_disk = self.get_source_disk(os_disk_id)
            os_disk_overrides = self.get_disk_overrides(source_os_disk)
            if row.get("OS_DISK_SKU"):
                os_disk_overrides["sku_name"] = row["OS_DISK_SKU"].strip()
            data_disk_sku_overrides = self.parse_data_disk_sku_overrides(row.get("DATA_DISK_SKUS", ""))

            if self.is_vm_cancelled(source_vm_name):
                self.update_status(source_vm_name, status="Cancelled", progress=100, details="Migration cancelled.")
                self.log(f"Migration cancelled for source VM {source_vm_name}.")
                return

            self.update_status(source_vm_name, status="Snapshotting", progress=30, details="Creating OS snapshot")
            os_snapshot_name = None
            if self.should_use_direct_disk_copy(source_os_disk):
                os_disk_overrides["_use_direct_copy"] = True
                os_disk_overrides["_source_disk_id"] = os_disk_id
                self.log(
                    f"Skipping OS snapshot for {source_vm_name}; using direct disk copy due to "
                    "PremiumV2_LRS cross-subscription limitation."
                )
            else:
                os_snapshot_name = self.create_snapshot(f"{target_vm_name}-os-snapshot", os_disk_id, target_rg, location)

            if self.is_vm_cancelled(source_vm_name):
                self.update_status(source_vm_name, status="Cancelled", progress=100, details="Migration cancelled.")
                self.log(f"Migration cancelled for source VM {source_vm_name}.")
                return

            self.update_status(source_vm_name, status="Disks", progress=50, details="Preparing data disks")
            data_disks = self.process_data_disks(
                source_vm_name,
                target_vm_name,
                source_rg,
                target_rg,
                location,
                zone,
                data_disk_sku_overrides,
            )

            if self.is_vm_cancelled(source_vm_name):
                self.update_status(source_vm_name, status="Cancelled", progress=100, details="Migration cancelled.")
                self.log(f"Migration cancelled for source VM {source_vm_name}.")
                return

            self.update_status(source_vm_name, status="Networking", progress=70, details="Cloning NSG and creating NIC")
            nsg_name = self.clone_nsg(source_vm_name, target_vm_name, source_rg, target_rg, location)
            # When a target VNet override is provided, use its name/rg for NIC creation
            vnet_name_for_nic = target_vnet_name
            vnet_rg_for_nic = target_vnet_rg
            nic_name = self.create_nic(
                vm_name=target_vm_name,
                vnet_name=vnet_name_for_nic,
                subnet_name=target_subnet_name,
                private_ip=target_private_ip,
                location=location,
                nic_rg=target_rg,
                vnet_rg=vnet_rg_for_nic,
                nsg_name=nsg_name,
                create_public_ip=create_public_ip,
            )
            if not target_private_ip and target_subnet_input:
                self.log(
                    f"Target subnet override detected for {source_vm_name}; "
                    "private IP will be dynamically assigned in target subnet."
                )

            self.update_status(source_vm_name, status="Provisioning", progress=90, details="Creating target VM")
            self.create_vm(
                vm_name=target_vm_name,
                location=location,
                vm_size=vm_size,
                os_type=os_type,
                os_snapshot_name=os_snapshot_name,
                data_disks=data_disks,
                nic_name=nic_name,
                target_rg=target_rg,
                zone=zone,
                is_trusted=trusted_launch,
                tags=tags,
                os_disk_overrides=os_disk_overrides,
                plan=vm_plan,
            )
            self.update_status(
                source_vm_name,
                status="Completed",
                progress=100,
                details=f"Migrated as target VM {target_vm_name}",
            )
            self.log(f"Migration completed for source VM {source_vm_name} to target VM {target_vm_name}.")
        except Exception as exc:
            self.update_status(source_vm_name, status="Error", progress=100, details=str(exc))
            self.log(f"Migration failed for source VM {source_vm_name}: {exc}")

    def run_migration(self, vm_rows):
        self.is_running = True
        self._cancel_event.clear()
        with self.lock:
            self._cancelled_vms.clear()
        self.log(f"Starting migration for {len(vm_rows)} VM(s).")
        try:
            self.precreate_shared_disks(vm_rows)
            with ThreadPoolExecutor(max_workers=self.threads) as executor:
                list(executor.map(self.migrate_single_vm, vm_rows))
            self.log("Migration job finished.")
        except Exception as exc:
            self.log(f"Migration job aborted: {exc}")
        finally:
            self.is_running = False
