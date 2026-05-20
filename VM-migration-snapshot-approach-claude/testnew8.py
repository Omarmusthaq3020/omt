import csv
import subprocess
import argparse
import threading
import json
from concurrent.futures import ThreadPoolExecutor
from azure.identity import AzureCliCredential
from azure.mgmt.compute import ComputeManagementClient
from azure.mgmt.compute.models import (
    DiskCreateOption, OSDisk, HardwareProfile,
    NetworkProfile, NetworkInterfaceReference,
    StorageProfile, ManagedDiskParameters, DataDisk,
    VirtualMachinePriorityTypes, VirtualMachineEvictionPolicyTypes, DiskSku,
)
from azure.mgmt.network import NetworkManagementClient
from azure.mgmt.network.models import (
    NetworkSecurityGroup, SecurityRule,
    NetworkInterface, NetworkInterfaceIPConfiguration,
    Subnet, PublicIPAddress, PublicIPAddressSku
)
# NEW: Import for managing resource groups via SDK
from azure.mgmt.resource import ResourceManagementClient
from azure.core.exceptions import ResourceNotFoundError, HttpResponseError
import time

# Global config
DRY_RUN = False
print_lock = threading.Lock()

def run_cmd(cmd):
    """
    Executes a shell command and returns its stdout.
    Prints stderr and handles dry run mode.
    """
    with print_lock:
        print(f"[CMD] {cmd}")
    if DRY_RUN:
        with print_lock:
            print("** Dry run mode: command not executed **")
        return ""
    try:
        result = subprocess.run(cmd, shell=True, check=True,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if result.stderr.strip():
            with print_lock:
                print(f"[stderr] {result.stderr.strip()}")
        return result.stdout.strip()
    except subprocess.CalledProcessError as e:
        with print_lock:
            print(f"[ERROR] {e.stderr.strip() if e.stderr else e}")
        return None

# --- REWRITTEN FUNCTION ---
def create_target_rg(resource_client, resource_group_name, location):
    """
    Creates the target resource group using the Azure SDK if it does not already exist.
    This is more robust than using the az cli.
    """
    with print_lock:
        print(f"Checking for resource group '{resource_group_name}' in location '{location}'...")
    
    if DRY_RUN:
        with print_lock:
            print(f"** Dry run mode: Would check/create resource group '{resource_group_name}' **")
        return

    try:
        # The SDK's check_existence is a simple boolean check
        exists = resource_client.resource_groups.check_existence(resource_group_name)
        
        if not exists:
            with print_lock:
                print(f"Resource group '{resource_group_name}' does not exist. Creating...")
            
            rg_params = {'location': location}
            resource_client.resource_groups.create_or_update(resource_group_name, rg_params)
            
            with print_lock:
                print(f"✅ Resource group '{resource_group_name}' created successfully.")
        else:
            with print_lock:
                print(f"Resource group '{resource_group_name}' already exists.")
                
    except HttpResponseError as e:
        with print_lock:
            print(f"❌ An Azure API error occurred while checking/creating RG '{resource_group_name}': {e.message}")
        # Re-raise the exception to stop the script, as this is a critical failure
        raise
    except Exception as e:
        with print_lock:
            print(f"❌ An unexpected error occurred while checking/creating RG '{resource_group_name}': {e}")
        raise

def get_disk_details_from_id(disk_id):
    """Parses a disk ID to get its RG and name. Handles case-insensitivity of 'resourceGroups'."""
    parts = disk_id.lower().split('/')
    try:
        rg_index = parts.index('resourcegroups') + 1
        name_index = parts.index('disks') + 1
        original_parts = disk_id.split('/')
        return original_parts[rg_index], original_parts[name_index]
    except (ValueError, IndexError):
        return None, None

def get_vm_data_disks(vm_name, resource_group, source_sub):
    """Retrieves a list of data disk dictionaries (id, lun, name) for a source VM."""
    output = run_cmd(f"az vm show -g \"{resource_group}\" -n \"{vm_name}\" --query 'storageProfile.dataDisks' -o json --subscription {source_sub}")
    if not output:
        return []
    
    data_disks_raw = json.loads(output)
    disks = []
    for disk in data_disks_raw:
        if "managedDisk" in disk and "id" in disk["managedDisk"]:
            disks.append({
                "id": disk["managedDisk"]["id"],
                "lun": disk["lun"],
                "name": disk["name"]
            })
    return disks

# <<< --- CHANGE #1: UPDATE THE FUNCTION SIGNATURE --- >>>
def process_data_disks(vm_name, source_rg, target_rg, location, source_sub, target_sub, shared_disk_registry, credential, zone):
    """
    Creates disks for a VM's data disks.
    - For NORMAL disks, it creates a snapshot and a new disk.
    - For SHARED disks, it looks up the pre-created disk from the registry.
    """
    with print_lock:
        print(f"\n💾 Processing data disks for VM: {vm_name}")

    compute_client = ComputeManagementClient(credential, target_sub)
    source_data_disks = get_vm_data_disks(vm_name, source_rg, source_sub)
    
    if not source_data_disks:
        with print_lock:
            print(f"No data disks found for VM: {vm_name}")
        return []

    target_data_disks_for_attachment = []

    for disk in source_data_disks:
        source_disk_id = disk["id"]
        lun = disk["lun"]
        
        if source_disk_id in shared_disk_registry:
            # ... (this part is correct and unchanged)
            target_disk_id = shared_disk_registry[source_disk_id]
            with print_lock:
                print(f"Attaching pre-created SHARED disk '{disk['name']}' (Target ID: ...{target_disk_id[-36:]})")
            target_data_disks_for_attachment.append(DataDisk(lun=lun, create_option=DiskCreateOption.attach, managed_disk=ManagedDiskParameters(id=target_disk_id)))
        else:
            with print_lock:
                print(f"Handling normal disk '{disk['name']}' for VM '{vm_name}'...")
            snap_name = f"{vm_name}-data-lun{lun}-snapshot"
            
            if DRY_RUN:
                with print_lock:
                    print(f"** Dry run: Would create snapshot '{snap_name}' and disk from it in RG '{target_rg}' **")
                disk_id_for_attach = f"/subscriptions/{target_sub}/resourceGroups/{target_rg}/providers/Microsoft.Compute/disks/{vm_name}-datadisk-lun{lun}"
            else:
                cmd = f"az snapshot create --name \"{snap_name}\" --resource-group \"{target_rg}\" --source \"{source_disk_id}\" --location \"{location}\" --subscription {target_sub}"
                run_cmd(cmd)
                
                data_disk_name = f"{vm_name}-datadisk-lun{lun}"
                snap_id = f"/subscriptions/{target_sub}/resourceGroups/{target_rg}/providers/Microsoft.Compute/snapshots/{snap_name}"

                # <<< --- CHANGE #2: MAKE THE DISK ZONAL IF NEEDED --- >>>
                disk_params = {
                    "location": location,
                    "creation_data": {
                        "create_option": DiskCreateOption.copy,
                        "source_resource_id": snap_id
                    }
                }
                # If the VM is zonal, the disk must also be created in that zone.
                if zone:
                    disk_params["zones"] = zone
                    with print_lock:
                        print(f"   Creating normal disk in Availability Zone: {zone[0]}")
                
                disk_obj = compute_client.disks.begin_create_or_update(
                    target_rg, data_disk_name, disk_params # Use the new params dict
                ).result()
                # <<< --- END OF CHANGE --- >>>

                disk_id_for_attach = disk_obj.id
                with print_lock:
                    print(f"Normal disk '{disk_obj.name}' created in RG '{target_rg}'.")
            
            target_data_disks_for_attachment.append(DataDisk(lun=lun, create_option=DiskCreateOption.attach, managed_disk=ManagedDiskParameters(id=disk_id_for_attach)))

    return target_data_disks_for_attachment

def create_snapshot(vm_name, resource_group, location, source_sub, target_sub):
    """
    Creates an OS disk snapshot of the source VM in the target subscription/resource group.
    """
    with print_lock:
        print(f"\n📦 Creating OS snapshot in target subscription for VM: {vm_name}")

    disk_id = run_cmd(f"az vm show -g \"{resource_group}\" -n \"{vm_name}\" --query 'storageProfile.osDisk.managedDisk.id' -o tsv --subscription {source_sub}")
    if not disk_id:
        with print_lock:
            print(f"❌ Could not find OS disk ID for VM: {vm_name}, skipping snapshot creation.")
        return None

    snap_name = f"{vm_name}-os-snapshot"
    if DRY_RUN:
        with print_lock:
            print(f"** Dry run mode: snapshot '{snap_name}' not created **")
        return snap_name
    
    # Assuming target RG for OS snapshot is the same as the source VM's RG
    cmd = f"az snapshot create --name \"{snap_name}\" --resource-group \"{resource_group}\" --source \"{disk_id}\" --location \"{location}\" --subscription {target_sub}"
    if run_cmd(cmd):
        with print_lock:
            print(f"OS snapshot '{snap_name}' created successfully.")
        return snap_name
    else:
        with print_lock:
            print(f"❌ Failed to create OS snapshot '{snap_name}' for VM: {vm_name}.")
        return None

# (The following functions: clone_nsg, create_nic, get_vm_zones, is_security_trusted, parse_tags, create_vm are unchanged and correct)
def clone_nsg(vm_name, source_rg, target_rg, location, source_sub, target_sub, credential):
    """
    Clones the NSG attached to the source VM's NIC to the target resource group
    using the Azure SDK. Correctly handles cases where the NSG is in a different
    resource group from the VM.
    """
    with print_lock:
        print(f"\n⚙️ Cloning NSG for VM: {vm_name}")

    try:
        source_network_client = NetworkManagementClient(credential, source_sub)
        target_network_client = NetworkManagementClient(credential, target_sub)

        # 1. Get NIC associated with the VM
        nic_id = run_cmd(f"az vm show -g \"{source_rg}\" -n \"{vm_name}\" --query 'networkProfile.networkInterfaces[0].id' -o tsv --subscription {source_sub}")
        if not nic_id:
            with print_lock:
                print(f"❌ Failed to get NIC ID for VM: {vm_name}, cannot clone NSG.")
            return None

        # 2. Get the source NIC details to find attached NSG
        nic_parts = nic_id.split("/")
        nic_name = nic_parts[-1]
        nic_rg_index = nic_parts.index("resourceGroups") + 1
        nic_rg = nic_parts[nic_rg_index]
        
        with print_lock:
            print(f"Retrieving source NIC '{nic_name}' from resource group '{nic_rg}'...")
        source_nic = source_network_client.network_interfaces.get(nic_rg, nic_name)

        if not source_nic.network_security_group:
            with print_lock:
                print(f"⚠️ No NSG attached to NIC '{nic_name}' of VM: {vm_name}. Skipping NSG cloning.")
            return None

        # 3. Get the source NSG details using the NSG's OWN resource group
        nsg_id = source_nic.network_security_group.id
        
        # --- CORRECTED LOGIC ---
        # Parse the NSG's name AND its own resource group from its full ID
        nsg_parts = nsg_id.split("/")
        source_nsg_name = nsg_parts[-1]
        nsg_rg_index = nsg_parts.index("resourceGroups") + 1
        source_nsg_rg = nsg_parts[nsg_rg_index] # This is the NSG's actual RG

        with print_lock:
            # Use the correct RG name in the log message and the get() call
            print(f"Retrieving source NSG '{source_nsg_name}' from its resource group '{source_nsg_rg}'...")
        
        # Use the parsed, correct resource group 'source_nsg_rg' instead of the VM's 'source_rg'
        source_nsg = source_network_client.network_security_groups.get(source_nsg_rg, source_nsg_name)
        # --- END OF CORRECTION ---

        with print_lock:
            print(f"Source NSG '{source_nsg_name}' retrieved successfully.")

        # Prepare security rules for the new NSG (no changes to this part)
        new_security_rules = []
        if source_nsg.security_rules:
            with print_lock:
                print(f"Copying {len(source_nsg.security_rules)} security rules from source NSG '{source_nsg.name}'...")
            for rule in source_nsg.security_rules:
                new_rule = SecurityRule(
                    protocol=rule.protocol, source_port_range=rule.source_port_range,
                    source_port_ranges=rule.source_port_ranges, destination_port_range=rule.destination_port_range,
                    destination_port_ranges=rule.destination_port_ranges, source_address_prefix=rule.source_address_prefix,
                    source_address_prefixes=rule.source_address_prefixes, destination_address_prefix=rule.destination_address_prefix,
                    destination_address_prefixes=rule.destination_address_prefixes, source_application_security_groups=rule.source_application_security_groups,
                    destination_application_security_groups=rule.destination_application_security_groups, access=rule.access,
                    priority=rule.priority, direction=rule.direction, description=rule.description, name=rule.name
                )
                new_security_rules.append(new_rule)
        else:
            with print_lock:
                print(f"No security rules found in source NSG '{source_nsg.name}'.")

        # Create the new NSG in the target RG (no changes to this part)
        new_nsg_definition = NetworkSecurityGroup(location=location, tags=source_nsg.tags, security_rules=new_security_rules)
        with print_lock:
            print(f"Creating NSG '{source_nsg_name}' in target resource group '{target_rg}' in subscription '{target_sub}'...")

        if DRY_RUN:
            with print_lock:
                print(f"** Dry run mode: NSG '{source_nsg_name}' not created/updated **")
            return source_nsg_name

        try:
            create_poller = target_network_client.network_security_groups.begin_create_or_update(
                target_rg, source_nsg_name, new_nsg_definition
            )
            target_nsg = create_poller.result()
            with print_lock:
                print(f"NSG '{source_nsg_name}' created successfully in resource group '{target_rg}'.")
            return target_nsg.name
        except HttpResponseError as http_err:
            if http_err.response.status_code == 409:
                with print_lock:
                    print(f"Warning: NSG '{source_nsg_name}' already exists in target resource group '{target_rg}'. Skipping creation/update.")
                return source_nsg_name
            else:
                raise http_err
        except Exception as e_inner:
            with print_lock:
                print(f"An unexpected error occurred while creating NSG '{source_nsg_name}': {e_inner}")
            return None

    except ResourceNotFoundError as e:
        with print_lock:
            print(f"Error: A specified network resource (NIC or NSG) was not found. Details: {e}")
        return None
    except Exception as e:
        with print_lock:
            print(f"An error occurred during NSG cloning for VM '{vm_name}': {e}")
        return None

def create_nic(vm_name, vnet_name, subnet_name, private_ip, location, nic_rg, vnet_rg, sub_id, nsg_name, create_public_ip, credential):
    """
    Creates a NIC with Accelerated Networking enabled.
    Optionally creates and attaches a new Public IP address.
    """
    with print_lock:
        print(f"\n🌐 Creating NIC for VM: {vm_name} using Azure SDK...")

    try:
        network_client = NetworkManagementClient(credential, sub_id)
        nic_name = f"{vm_name}-nic"

        # 1. Get Virtual Network and Subnet details
        with print_lock:
            print(f"Retrieving VNet '{vnet_name}' (in RG '{vnet_rg}') and Subnet '{subnet_name}'...")
        vnet_obj = network_client.virtual_networks.get(vnet_rg, vnet_name)
        subnet_id = next((s.id for s in vnet_obj.subnets if s.name.lower() == subnet_name.lower()), None)
        if not subnet_id:
            raise ResourceNotFoundError(f"Subnet '{subnet_name}' not found in VNet '{vnet_name}' (in RG '{vnet_rg}').")
        with print_lock:
            print(f"VNet and Subnet found.")

        # 2. Create Public IP if requested
        public_ip_ref = None
        if create_public_ip:
            pip_name = f"{vm_name}-pip"
            with print_lock:
                print(f"Creating Public IP Address '{pip_name}'...")
            
            if DRY_RUN:
                with print_lock:
                    print(f"** Dry run mode: Public IP '{pip_name}' not created **")
            else:
                pip_params = PublicIPAddress(
                    location=location, sku=PublicIPAddressSku(name="Standard"),
                    public_ip_allocation_method="Static"
                )
                pip_poller = network_client.public_ip_addresses.begin_create_or_update(nic_rg, pip_name, pip_params)
                public_ip_ref = pip_poller.result()
                with print_lock:
                    print(f"Public IP '{public_ip_ref.name}' created successfully with IP: {public_ip_ref.ip_address}")

        # 3. Prepare NSG association if applicable
        nsg_obj_ref = None
        if nsg_name:
            nsg_id = f"/subscriptions/{sub_id}/resourceGroups/{nic_rg}/providers/Microsoft.Network/networkSecurityGroups/{nsg_name}"
            nsg_obj_ref = NetworkSecurityGroup(id=nsg_id)
            with print_lock:
                print(f"Associating NIC with NSG: '{nsg_name}'.")

        # 4. Define IP Configuration
        ip_config = NetworkInterfaceIPConfiguration(
            name="ipconfig1", private_ip_address=private_ip, private_ip_allocation_method="Static",
            subnet=Subnet(id=subnet_id), public_ip_address=public_ip_ref
        )

        # 5. Define NIC with Accelerated Networking enabled
        with print_lock:
            print("   Enabling Accelerated Networking for this NIC.")
        nic_params = NetworkInterface(
            location=location,
            enable_accelerated_networking=True,  # <-- THE NEW PARAMETER
            ip_configurations=[ip_config],
            network_security_group=nsg_obj_ref
        )
        with print_lock:
            print(f"Creating NIC '{nic_name}' in resource group '{nic_rg}'...")

        if DRY_RUN:
            with print_lock:
                print(f"** Dry run mode: NIC '{nic_name}' not created **")
            return nic_name

        # 6. Create NIC
        nic_poller = network_client.network_interfaces.begin_create_or_update(nic_rg, nic_name, nic_params)
        nic_result = nic_poller.result()
        with print_lock:
            print(f"NIC '{nic_result.name}' created successfully. ID: {nic_result.id}")
        return nic_result.name

    except ResourceNotFoundError as e:
        with print_lock:
            print(f"❌ Error during NIC creation: {e}. Please ensure VNet/Subnet exist in the correct RGs.")
        return None
    except HttpResponseError as e:
        with print_lock:
            # Check for specific Accelerated Networking error
            if "AcceleratedNetworkingNotSupported" in e.message:
                print(f"❌ Azure API error: Accelerated Networking is not supported for the VM size or OS of '{vm_name}'.")
                print("   Consider adding logic to disable this feature based on the source VM's configuration.")
            else:
                print(f"❌ Azure API error during NIC creation: {e.message} (Code: {e.reason}).")
        return None
    except Exception as e:
        with print_lock:
            print(f"❌ An unexpected error occurred during NIC creation for VM '{vm_name}': {e}")
        return None

def get_vm_zones(vm_name, resource_group, source_sub):
    """
    Retrieves the availability zones for a given VM.
    """
    output = run_cmd(f"az vm show -g \"{resource_group}\" -n \"{vm_name}\" --query 'zones' -o tsv --subscription {source_sub}")
    if output:
        zones = [zone for zone in output.strip().split() if zone]
        return zones
    return None

def is_security_trusted(vm_name, resource_group, source_sub):
    """
    Checks if a VM is configured with Trusted Launch security type.
    """
    output = run_cmd(f"az vm show -g \"{resource_group}\" -n \"{vm_name}\" --query 'securityProfile.securityType' -o tsv --subscription {source_sub}")
    return output and output.strip().lower() == "trustedlaunch"

def parse_tags(tag_string):
    """
    Parses a JSON string of tags into a dictionary.
    """
    try:
        return json.loads(tag_string) if tag_string else {}
    except json.JSONDecodeError:
        with print_lock:
            print(f"[WARN] Invalid JSON in tags: {tag_string}")
        return {}

def create_vm(compute_client, vm_name, location, vm_size, os_type, os_snap, data_disks_to_attach, nic_name, target_rg, sub_id, zone, is_spot, spot_mode, is_trusted, tags):
    """
    Creates a new virtual machine in the target resource group from snapshots.
    Accepts a list of pre-configured DataDisk objects.
    """
    with print_lock:
        print(f"\n🚀 Creating VM '{vm_name}' in resource group '{target_rg}'...")

    os_disk_name = f"{vm_name}-osdisk"
    os_snap_id = f"/subscriptions/{sub_id}/resourceGroups/{target_rg}/providers/Microsoft.Compute/snapshots/{os_snap}"
    nic_id = f"/subscriptions/{sub_id}/resourceGroups/{target_rg}/providers/Microsoft.Network/networkInterfaces/{nic_name}"

    if DRY_RUN:
        with print_lock:
            print(f"** Dry run mode: VM '{vm_name}' and disks not created **")
            print(f"** Would attach {len(data_disks_to_attach)} data disk(s).")
        return

    with print_lock:
        print(f"Creating OS disk '{os_disk_name}' from snapshot '{os_snap}'...")
    disk = compute_client.disks.begin_create_or_update(
        target_rg, os_disk_name, {"location": location, "zones": zone, "creation_data": {"create_option": DiskCreateOption.copy, "source_resource_id": os_snap_id}, "os_type": os_type}
    ).result()
    with print_lock:
        print(f"OS disk '{os_disk_name}' created.")

    with print_lock:
        print(f"Preparing to attach {len(data_disks_to_attach)} data disk(s)...")

    vm_params = {
        "location": location,
        "hardware_profile": HardwareProfile(vm_size=vm_size),
        "storage_profile": StorageProfile(
            os_disk=OSDisk(
                create_option=DiskCreateOption.attach,
                managed_disk=ManagedDiskParameters(id=disk.id),
                name=disk.name,
                os_type=os_type
            ),
            data_disks=data_disks_to_attach
        ),
        "network_profile": NetworkProfile(network_interfaces=[NetworkInterfaceReference(id=nic_id)]),
        "tags": tags,
        "diagnostics_profile": {"boot_diagnostics": {"enabled": True}}
    }

    if zone:
        vm_params["zones"] = zone

    if is_spot:
        vm_params["priority"] = VirtualMachinePriorityTypes.spot
        vm_params["eviction_policy"] = VirtualMachineEvictionPolicyTypes.deallocate
        if spot_mode == "capacity-only":
            vm_params["scheduling_policy"] = {"capacity_reservation_group": {"policy": "CapacityOnly"}}

    if is_trusted:
        vm_params["security_profile"] = {"security_type": "TrustedLaunch"}

    try:
        compute_client.virtual_machines.begin_create_or_update(target_rg, vm_name, vm_params).result()
        with print_lock:
            print(f"VM '{vm_name}' creation initiated successfully. It may take some time to fully deploy.")
    except Exception as e:
        with print_lock:
            print(f"❌ Error creating VM '{vm_name}': {e}")


def migrate_vm(row, args, compute_client, resource_client, credential, shared_disk_registry):
    """
    Orchestrates the migration of a single VM, assuming shared resources are pre-created.
    """
    vm_name = row["NAME"]
    location = row["LOCATION"]
    os_type = row["OPERATING_SYSTEM"]
    vm_size = row["SIZE"]
    vnet = row["VIRTUAL_NETWORK"]
    private_ip = row["PRIVATE_IP_ADDRESS"]
    subnet = row["SUBNET"]
    tags = parse_tags(row.get("TAGS", ""))

    source_rg = row["RESOURCE_GROUP"]
    target_rg = source_rg 
    vnet_rg = row.get("VNET_RG") or target_rg
    create_pip = bool(row.get("PUBLIC_IP_ADDRESS", "").strip())
    
    with print_lock:
        print(f"\n🚧 Starting migration for VM: {vm_name} in source RG: {source_rg}")

    create_target_rg(resource_client, target_rg, location)

    os_snapshot = create_snapshot(vm_name, source_rg, location, args.source_sub, args.target_sub)
    if not os_snapshot:
        with print_lock:
            print(f"❌ Skipping VM {vm_name} due to missing OS snapshot")
        return

    # <<< --- CHANGE #1: GET THE ZONE FIRST --- >>>
    zone = get_vm_zones(vm_name, source_rg, args.source_sub)

    # <<< --- CHANGE #2: PASS THE ZONE INTO THE FUNCTION --- >>>
    data_disks_to_attach = process_data_disks(
        vm_name, source_rg, target_rg, location, args.source_sub, args.target_sub,
        shared_disk_registry, credential, zone # <-- Pass the zone here
    )

    nic_name = None
    if not args.no_nic:
        nsg_name = clone_nsg(vm_name, source_rg, target_rg, location, args.source_sub, args.target_sub, credential)
        nic_name = create_nic(
            vm_name, vnet, subnet, private_ip, location, 
            target_rg, vnet_rg, args.target_sub, nsg_name, create_pip, credential
        )
    else:
        with print_lock:
            print(f"Skipping NIC creation for VM {vm_name} as --no-nic was specified.")

    if not nic_name and not args.no_nic:
        with print_lock:
            print(f"❌ Skipping VM {vm_name} due to failed NIC creation.")
        return

    # The zone is already fetched, so this line is no longer needed here.
    # zone = get_vm_zones(vm_name, source_rg, args.source_sub) 
    is_trusted = is_security_trusted(vm_name, source_rg, args.source_sub)

    if not args.no_vm:
        create_vm(compute_client, vm_name, location, vm_size, os_type, os_snapshot, data_disks_to_attach, nic_name, target_rg, args.target_sub, zone, args.enable_spot, args.spot_mode, is_trusted, tags)
        with print_lock:
            print(f"✅ Migration process initiated for VM: {vm_name}. Verify deployment status in Azure Portal.")
    else:
        with print_lock:
            print(f"Skipping VM creation for {vm_name} as --no-vm was specified.")

def main():
    """
    Main function to parse arguments and orchestrate VM migration in logical phases.
    """
    global DRY_RUN
    # --- Argument Parsing ---
    parser = argparse.ArgumentParser(description="Migrates Azure VMs based on a CSV configuration.")
    parser.add_argument("--csv", required=True, help="Path to the CSV file containing VM details.")
    parser.add_argument("--source-sub", required=True, help="Source Azure subscription ID.")
    parser.add_argument("--target-sub", required=True, help="Target Azure subscription ID.")
    parser.add_argument("--dry-run", action="store_true", help="Perform a dry run without making actual changes.")
    parser.add_argument("--threads", type=int, default=4, help="Number of concurrent threads for migration tasks.")
    parser.add_argument("--no-vm", action="store_true", help="Do not create the virtual machine, only perform disk and NSG tasks.")
    parser.add_argument("--no-nic", action="store_true", help="Do not create the Network Interface Card (and skip NSG cloning).")
    parser.add_argument("--enable-spot", action="store_true", help="Enable Spot VM priority for the new VM.")
    parser.add_argument("--spot-mode", choices=["capacity-only", "standard"], default="standard", help="Spot VM eviction policy.")
    args = parser.parse_args()
    
    DRY_RUN = args.dry_run
    
    with print_lock:
        print("Authenticating to Azure using AzureCliCredential...")
    credential = AzureCliCredential()
    with print_lock:
        print("Authentication successful.")

    # --- Client Initialization ---
    compute_client = ComputeManagementClient(credential, args.target_sub)
    resource_client = ResourceManagementClient(credential, args.target_sub) # For managing RGs

    with open(args.csv, newline='', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        vm_rows = [{k.strip().upper().replace(" ", "_"): v.strip() for k, v in row.items()} for row in reader]

    first_location = vm_rows[0]['LOCATION'] if vm_rows else 'eastus'

    # === PHASE 1: IDENTIFY AND CREATE ALL REQUIRED RESOURCE GROUPS UPFRONT ===
    with print_lock:
        print("\n🏛️  PHASE 1: Identifying and creating all required Resource Groups...")
    
    required_rgs = set()
    for row in vm_rows:
        # The RG for the VM, its NICs, and its non-shared disks
        required_rgs.add(row["RESOURCE_GROUP"])

    # This loop is just to identify RGs for shared disks, no creation yet
    disk_usage_map_for_rg_scan = {}
    for row in vm_rows:
        data_disks = get_vm_data_disks(row["NAME"], row["RESOURCE_GROUP"], args.source_sub)
        for disk in data_disks:
            disk_id = disk["id"]
            if disk_id not in disk_usage_map_for_rg_scan:
                disk_usage_map_for_rg_scan[disk_id] = 0
            disk_usage_map_for_rg_scan[disk_id] += 1
    
    for disk_id, count in disk_usage_map_for_rg_scan.items():
        if count > 1:
            rg_name, _ = get_disk_details_from_id(disk_id)
            if rg_name:
                required_rgs.add(rg_name)
    
    with print_lock:
        print(f"Found {len(required_rgs)} unique resource groups to check/create: {list(required_rgs)}")

    for rg_name in required_rgs:
        create_target_rg(resource_client, rg_name, first_location)
    
    with print_lock:
        print("✅ PHASE 1 Finished. All required resource groups are now present in the target subscription.")

    # === PHASE 2: PRE-COMPUTATION FOR SHARED DISKS ===
    with print_lock:
        print("\n🔍 PHASE 2: Starting pre-computation to identify shared disks and zones...")
    disk_usage_map = {}
    disk_zone_map = {}
    
    for row in vm_rows:
        vm_name = row["NAME"]
        source_rg = row["RESOURCE_GROUP"]
        vm_az = row.get("AVAILABILITY_ZONE")
        
        with print_lock:
            print(f"   Querying data disks for VM: {vm_name} (Zone: {vm_az or 'None'}) in RG: {source_rg}")
        data_disks = get_vm_data_disks(vm_name, source_rg, args.source_sub)

        for disk in data_disks:
            disk_id = disk["id"]
            if disk_id not in disk_usage_map:
                disk_usage_map[disk_id] = []
            disk_usage_map[disk_id].append(vm_name)
            
            if disk_id not in disk_zone_map:
                disk_zone_map[disk_id] = set()
            if vm_az:
                disk_zone_map[disk_id].add(vm_az)
    
    with print_lock:
        print("✅ PHASE 2 Finished. Shared disks and their required zones identified.")

    # === PHASE 3: CREATE SHARED RESOURCES (SEQUENTIAL & ZONE-AWARE) ===
    with print_lock:
        print("\n⚙️ PHASE 3: Creating all shared resources sequentially...")
    
    shared_disk_registry = {}
    for source_disk_id, users in disk_usage_map.items():
        if len(users) > 1:
            with print_lock:
                print(f"   Processing shared disk for {len(users)} users: {', '.join(users)}")
            
            required_zones = disk_zone_map.get(source_disk_id, set())
            if len(required_zones) > 1:
                with print_lock:
                    print(f"   ❌ FATAL ERROR: Shared disk (ID: ...{source_disk_id[-36:]}) is used by VMs in multiple zones: {list(required_zones)}.")
                    print("   This is not a supported configuration in Azure. Please correct your CSV. Aborting.")
                exit(1)
            target_zone = [list(required_zones)[0]] if required_zones else None
            
            source_max_shares_str = run_cmd(f"az disk show --ids \"{source_disk_id}\" --query maxShares -o tsv --subscription {args.source_sub}")
            try:
                target_max_shares = int(source_max_shares_str)
                with print_lock:
                    print(f"   Source disk has max_shares={target_max_shares}. Replicating this value.")
            except (ValueError, TypeError):
                target_max_shares = len(users)
                with print_lock:
                    print(f"   [WARN] Could not determine source max_shares. Defaulting to number of users in CSV: {target_max_shares}")

            source_disk_rg, source_disk_name = get_disk_details_from_id(source_disk_id)
            if not source_disk_rg:
                with print_lock:
                    print(f"   ❌ ERROR: Could not parse RG for shared disk {source_disk_id}, skipping.")
                continue

            # RG is already created, we can proceed directly
            target_shared_disk_rg = source_disk_rg
            snap_name = f"{source_disk_name}-shared-snapshot"
            
            if DRY_RUN:
                with print_lock:
                    print(f"   ** Dry run: Would create shared snapshot and disk '{source_disk_name}' as Premium_LRS with max_shares={target_max_shares} in RG '{target_shared_disk_rg}' and Zone '{target_zone}' **")
                target_disk_id = f"/subscriptions/{args.target_sub}/resourceGroups/{target_shared_disk_rg}/providers/Microsoft.Compute/disks/{source_disk_name}"
            else:
                cmd = f"az snapshot create --name \"{snap_name}\" --resource-group \"{target_shared_disk_rg}\" --source \"{source_disk_id}\" --location \"{first_location}\" --subscription {args.target_sub}"
                run_cmd(cmd)

                snap_id = f"/subscriptions/{args.target_sub}/resourceGroups/{target_shared_disk_rg}/providers/Microsoft.Compute/snapshots/{snap_name}"
                
                disk_params = {
                    "location": first_location, 
                    "sku": DiskSku(name='Premium_LRS'),
                    "creation_data": {"create_option": DiskCreateOption.copy, "source_resource_id": snap_id},
                    "max_shares": target_max_shares
                }

                if target_zone:
                    disk_params["zones"] = target_zone
                    with print_lock:
                        print(f"   Creating shared disk in Availability Zone: {target_zone[0]}")
                else:
                    with print_lock:
                        print("   Creating shared disk as a regional (non-zonal) resource.")

                disk_obj = compute_client.disks.begin_create_or_update(target_shared_disk_rg, source_disk_name, disk_params).result()
                target_disk_id = disk_obj.id
                with print_lock:
                    print(f"   ✅ Shared disk '{disk_obj.name}' created as {disk_obj.sku.name} in RG '{target_shared_disk_rg}'.")
            
            shared_disk_registry[source_disk_id] = target_disk_id

    with print_lock:
        print("✅ PHASE 3 Finished. All shared resources are now created with correct properties.")

    # === PHASE 4: CREATE VMs (PARALLEL) ===
    with print_lock:
        print("\n🚀 PHASE 4: Starting parallel migration of individual VMs...")

    with ThreadPoolExecutor(max_workers=args.threads) as executor:
        futures = [executor.submit(migrate_vm, row, args, compute_client, resource_client, credential, shared_disk_registry) for row in vm_rows]
        for future in futures:
            future.result()

    print("\n\n🎉 All migration tasks complete.")

if __name__ == "__main__":
    main()