#!/usr/bin/env python3
# Rompelhd like a plastic chain

import subprocess
import sys
import re
import json
import os

class bcolors:
    HEADER = '\033[95m' if sys.stdout.isatty() else ''
    OKBLUE = '\033[94m' if sys.stdout.isatty() else ''
    OKGREEN = '\033[92m' if sys.stdout.isatty() else ''
    WARNING = '\033[93m' if sys.stdout.isatty() else ''
    FAIL = '\033[91m' if sys.stdout.isatty() else ''
    ENDC = '\033[0m' if sys.stdout.isatty() else ''

def run_smartctl(dev):
    try:
        info_cmd = ['smartctl', '-i', '-d', 'sat', '--nocheck=standby', dev]
        info_process = subprocess.run(info_cmd, capture_output=True, text=True)
        info_output = info_process.stdout + info_process.stderr
        if "SMART support is: Unavailable" in info_output:
            return None, f"The device {dev} does not support SMART"
        cmd = ['smartctl', '-x', '-d', 'sat', '--nocheck=standby', dev]
        process = subprocess.run(cmd, capture_output=True, text=True)
        output = process.stdout + process.stderr
        if "=== START OF INFORMATION SECTION ===" in output:
            return output, None
        return None, f"Could not obtain SMART data for {dev}. Error: {output[:100]}..."
    except Exception as e:
        return None, f"Unexpected error on {dev}: {str(e)}"

def get_blockdevices():
    try:
        output = subprocess.check_output(['lsblk', '-b', '-o', 'NAME,TYPE,SIZE,FSUSED,ROTA', '-J'], text=True)
        return json.loads(output)['blockdevices']
    except (subprocess.CalledProcessError, json.JSONDecodeError):
        return []

def get_model(output):
    match = re.search(r'(?:Device Model|Model Family):\s+(.+)', output)
    return match.group(1).strip() if match else "Unknown Model"

def get_firmware(output):
    match = re.search(r'Firmware Version:\s+(.+)', output)
    return match.group(1).strip() if match else "Unknown"

def get_capacity(output):
    match = re.search(r'User Capacity:\s+[\d,]+ bytes \[([^\]]+)\]', output)
    return match.group(1) if match else "Unknown"

def get_rotation_rate(output):
    match = re.search(r'Rotation Rate:\s+(.+)', output)
    if match:
        return match.group(1).strip()
    return "SSD" if "Solid State Device" in output else "Unknown"

def get_overall_health(output):
    match = re.search(r'SMART overall-health self-assessment test result:\s+(\w+)', output)
    return match.group(1) if match else "Unknown"

def parse_smart_attributes(output):
    attributes = {}
    attr_regex = re.compile(r'^\s*(\d+)\s+(\S+)\s+[\w\-]+\s+(\d+)\s+(\d+)\s+(\d+)\s+.*?\s+(\d+)', re.MULTILINE)
    for match in attr_regex.finditer(output):
        id_ = int(match.group(1))
        name = match.group(2)
        value = int(match.group(3))
        worst = int(match.group(4))
        thresh = int(match.group(5))
        raw = int(match.group(6))
        attributes[id_] = {'name': name, 'value': value, 'worst': worst, 'thresh': thresh, 'raw': raw}
    return attributes

def get_power_on_hours(output, attributes):
    if 9 in attributes:
        hours = attributes[9]['raw']
        if hours > 0:
            return hours
    
    attr_match = re.search(r'\s*9\s+Power_On_Hours\s+.*?(\d+)\s*$', output, re.MULTILINE)
    if attr_match:
        return int(attr_match.group(1))
    
    line_match = re.search(r'Power[-_]?On[-_]?Hours[:\s]+(\d+)', output, re.IGNORECASE)
    if line_match:
        return int(line_match.group(1))
    
    return None

def get_temperature(output, attributes):
    for id_ in [194, 190, 231]:
        if id_ in attributes:
            temp = attributes[id_]['raw']
            if 10 <= temp <= 70:
                return temp
    
    temp_match = re.search(r'Temperature_Celsius\s+.*?(\d+)\s*\(Min/Max', output)
    if temp_match:
        return int(temp_match.group(1))
    
    current_match = re.search(r'Current Temperature:\s*(\d+)', output)
    if current_match:
        return int(current_match.group(1))
    
    return None

def get_error_log(output):
    errors = []
    error_count_match = re.search(r'Device Error Count:\s+(\d+)', output)
    error_count = int(error_count_match.group(1)) if error_count_match else 0
    if error_count > 0:
        error_regex = re.compile(r'Error \d+\s*\[.*?\].*?Error:\s*(\w+(?:,\s*\w+)*).*?(\d+)\s*hours', re.MULTILINE | re.DOTALL)
        for match in error_regex.finditer(output):
            error_type = match.group(1)
            hours = match.group(2)
            errors.append({'type': error_type, 'hours': hours})
    return error_count, errors[:3]

def get_sata_phy_counters(output):
    counters = {}
    counter_regex = re.compile(r'0x[0-9a-f]{4}\s+\d+\s+(\d+)\s+(.*?)$', re.MULTILINE)
    for match in counter_regex.finditer(output):
        value = int(match.group(1))
        desc = match.group(2).strip()
        if value > 0 and any(keyword in desc.lower() for keyword in ['crc', 'icrc', 'comreset', 'command failed']):
            counters[desc] = value
    return counters

def calculate_health(overall, attributes, error_count):
    if overall == 'FAILED':
        return 0
    health = 100
    if 5 in attributes:
        health -= min(attributes[5]['raw'] * 1, 30)  # More severe penalty for reallocated sectors
    if 197 in attributes:
        health -= min(attributes[197]['raw'] * 2, 40)  # Severe penalty for pending sectors
    if 198 in attributes:
        health -= min(attributes[198]['raw'] * 2, 40)
    if 199 in attributes:
        health -= min(attributes[199]['raw'] * 0.2, 15)  # Connection errors
    if 191 in attributes:
        health -= min(attributes[191]['raw'] * 0.1, 5)
    if 193 in attributes and attributes[193]['raw'] > 500000:
        health -= 10  # Very high
    elif 193 in attributes and attributes[193]['raw'] > 100000:
        health -= 5
    if error_count > 50:
        health -= 20
    elif error_count > 10:
        health -= 10
    return max(0, min(100, int(health)))

def human_time(hours):
    if hours is None:
        return "Unknown", "Unknown"
    days = hours / 24
    years = days / 365
    return f"{hours:,} hours", f"{days:.1f} days / {years:.1f} years"

def print_disk_info(dev, output, disk_data, warnings):
    model = get_model(output)
    firmware = get_firmware(output)
    capacity = get_capacity(output)
    rotation = get_rotation_rate(output)
    overall = get_overall_health(output)
    attributes = parse_smart_attributes(output)
    error_count, errors = get_error_log(output)
    sata_counters = get_sata_phy_counters(output)
    health = calculate_health(overall, attributes, error_count)
    power_on_hours = get_power_on_hours(output, attributes)
    power_on_str, approx_str = human_time(power_on_hours)
    temp = get_temperature(output, attributes)

    disk_name = dev.split('/')[-1]
    total_size = int(disk_data['size']) if disk_data else 0
    total_size_gb = total_size / (1024 ** 3) if total_size else 0
    used = sum(int(c['fsused'] or 0) for c in disk_data.get('children', []) if c['fsused'] is not None)
    used_gb = used / (1024 ** 3) if total_size else 0
    percent = (used / total_size * 100) if total_size > 0 else 0
    usage = f"{used_gb:.1f} GB used of {total_size_gb:.1f} GB ({percent:.1f}%)" if total_size else "Unknown"

    print(f"{bcolors.HEADER}{'=' * 60}{bcolors.ENDC}")
    print(f"{bcolors.OKBLUE}Disk: {disk_name} ({model}){bcolors.ENDC}")
    print(f"  Type: {'SSD' if disk_data and disk_data['rota'] == '0' else 'HDD'}")
    print(f"  Firmware: {firmware}")
    print(f"  Capacity: {capacity}")
    print(f"  Usage: {usage}")
    print(f"  Rotation: {rotation}")
    print(f"  SMART Status: {overall}")
    print(f"  Health: {health}% {'(Warning)' if health < 80 else '(Good)'}")
    print(f"  Power On Time: {power_on_str} ({approx_str})")
    print(f"  Temperature: {temp if temp else 'Unknown'} °C {'(High)' if temp and temp > 50 else ''}")
    
    print(f"  Disk Status:")
    key_attrs = {
        5: "Reallocated Sectors",
        197: "Pending Sectors",
        198: "Uncorrectable Sectors",
        199: "Connection Errors",
        191: "Shock Events",
        193: "Load Cycles",
        196: "Reallocation Events",
        220: "Disk Shift",
    }
    for id_, name in key_attrs.items():
        if id_ in attributes:
            value = attributes[id_]['raw']
            status = "OK" if value == 0 else "Warning"
            if id_ == 193 and value > 100000:
                warnings.append(f"{disk_name} - {name}: {value:,} (Very high)")
            elif value > 0:
                warnings.append(f"{disk_name} - {name}: {value:,}")
            print(f"    {name}: {value:,} ({status})")

    if error_count > 0:
        print(f"  Detected Errors: {error_count} in total")
        for error in errors:
            print(f"    Error: {error['type']} at {error['hours']} hours")
            warnings.append(f"{disk_name} - Error: {error['type']} at {error['hours']} hours")
        print(f"  Action: Check cables and run: sudo smartctl -t long {dev}")

    if sata_counters:
        print(f"  Connection Issues:")
        for desc, value in sata_counters.items():
            print(f"    {desc}: {value}")
            warnings.append(f"{disk_name} - {desc}: {value}")
        print(f"  Action: Replace the SATA cable of {dev} and check connections.")

    if health < 80:
        warnings.append(f"{disk_name} - Low health: {health}% - Back up and consider replacing.")
    if temp and temp > 50:
        warnings.append(f"{disk_name} - High temperature: {temp} °C - Improve ventilation.")

def main():
    if os.getuid() != 0:
        print(f"{bcolors.FAIL}This script requires sudo to access SMART data.{bcolors.ENDC}")
        sys.exit(1)

    blockdevices = get_blockdevices()
    devices = sys.argv[1:]
    warnings = []

    if not devices:
        devices = ['/dev/' + d['name'] for d in blockdevices if d['type'] in ['disk', 'zvol']]

    for dev in devices:
        disk_name = dev.split('/')[-1]
        disk_data = next((d for d in blockdevices if d['name'] == disk_name), None)
        if disk_name.startswith('zd'):
            print(f"{bcolors.FAIL}The device {dev} does not support SMART (ZFS volume).{bcolors.ENDC}\n")
            continue
        output, error = run_smartctl(dev)
        if not output:
            print(f"{bcolors.FAIL}{error}{bcolors.ENDC}\n")
            continue
        print_disk_info(dev, output, disk_data, warnings)

    if warnings:
        print(f"{bcolors.WARNING}Summary of issues and actions:{bcolors.ENDC}")
        for warning in warnings:
            print(f"  - {warning}")

if __name__ == "__main__":
    main()
