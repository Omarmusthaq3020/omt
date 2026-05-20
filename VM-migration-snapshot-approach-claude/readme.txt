
#NOTES: 
1) This script can be ran only in AZURE CLI TERMINAL. 
2) Make sure to create the Virtual Network with the same name and in the same resource group in target.
3) Download the CSV file with all the details like Zones, SKU, Virtual Network and Subnet. Refer to the sample CSV provided in the same location.
4) Add a Public IP column if new public IP's are required, Otherwise remove that column then VM will be created without Public IP's.
5) Add a new column called 'VNET RG' in the CSV file and mention the vnet's rg for the same for all VM's.
Steps:

1.pip install --user azure-mgmt-compute azure-identity azure-mgmt-network azure-mgmt-resource

2.dos2unix testnew.py  #to convert Windows-style line endings (CRLF) to Unix-style line endings (LF).

3.dos2unix AzureVirtualMachines.csv  #change based on name of csv file. 

4.python testnew-v2.py --csv AzureVirtualMachines15.csv --source-sub 0f4d9df5-5fbf-4bad-a7ae-18f682f5e32e --target-sub 3425a1fe-8086-4205-aea4-7b323ae5d75a --threads 2

# To enable spot instance add
--enable-spot --spot-mode capacity-only

# Create disks only, skip NIC and VM:
--no-vm --no-nic

#Create disks + NIC, skip VM:
--no-vm
