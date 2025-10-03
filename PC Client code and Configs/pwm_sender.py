import asyncio
import re
import json
import socket
# Import necessary components for OSC handling
from pythonosc.dispatcher import Dispatcher
from pythonosc import osc_server
# We use standard socket for sending, but keep pythonosc for receiving

# --- PCA9685 Configuration ---
# The PCA9685 uses 12-bit PWM, so values range from 0 (off) to 4095 (full on).
PWM_MAX_VALUE = 4095
# !!! CRITICAL CHANGE: TOTAL CHANNELS NOW MATCHES THE 12 PCA9685 BOARDS !!!
TOTAL_MOTORS = 192 # 12 boards * 16 channels = 192 total channels

"""VRCHAT & AVATAR CONFIG--------------------------------------------------------------------------------------------"""
# The user's original code relies on this file, so we must assume it exists.
try:
    with open('server_config.json', 'r') as config:
        config_str = config.read()
        print("Configuration file 'server_config.json' loaded.")
    VestData = json.loads(config_str)['VestConfig']
except FileNotFoundError:
    print("Error: 'server_config.json' not found. Using default placeholder values.")
    VestData = [
        {'VestHostname': '192.168.1.100'},
        {'VestPort': '4210'},
        {'BufferLength': '100'},
        {'MotorLimits': '[0.2, 1.0]'}
    ]

"""VEST CONFIG (UDP Sender Configuration)-----------------------------------------------------------------------------"""
# UDP Destination (The ESP32's IP)
VestIP = VestData[0]['VestHostname']
print(f"VestIP (Target ESP32 IP) = {VestIP}")
VestPort = int(VestData[1]['VestPort'])
print(f"VestPort = {VestPort}")
# Buffer length in seconds
buffer_length = float(int(VestData[2]['BufferLength'])/1000)
print(f"Buffer Length = {int(VestData[2]['BufferLength'])}ms")

MotorLimits = json.loads(VestData[3]['MotorLimits'])
print("Setting Motor Limits...")
MotorMin = float(MotorLimits[0])
print(f"Min = {100 * MotorMin}%")
MotorMax = float(MotorLimits[1])
print(f"Max = {100 * MotorMax}%")

# Create a standard UDP socket client for sending the raw data array
try:
    # AF_INET for IPv4, SOCK_DGRAM for UDP
    udp_client_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    print(f'UDP Sender established on target: {VestIP}:{VestPort}')
except Exception as e:
    print(f"Error establishing UDP socket: {e}")

"""OSC Receiver and Buffering Logic-----------------------------------------------------------------------------------"""

# This array will hold 192 scaled float values (0.0 to 1.0)
buffered_array = [float(0)] * TOTAL_MOTORS

def motor_handler(address, *args):
    """Handles incoming OSC messages and buffers the scaled motor values (0.0 to 1.0)."""
    global buffered_array

    # motor_index extracts the number from the OSC address string (e.g., /Front0 -> 0)
    try:
        motor_index = int(re.search(r'\d+', address).group())
    except AttributeError:
        print(f"Warning: Could not extract motor index from address {address}")
        return

    # motor_val extracts the float value (expected 0.0 to 1.0)
    try:
        motor_val = float(args[0]) 
    except (IndexError, ValueError, TypeError):
        # Handles cases where args might be empty or non-numeric
        print(f"Warning: Could not parse motor value from args {args} in {address}")
        return

    # Calculate the scaled motor value based on MotorMin/MotorMax
    ScaledVal = 0.0
    if motor_val > 0.0:
        ScaledVal = MotorMin + (MotorMax - MotorMin) * motor_val
        # Clamp minimum value to MotorMin
        ScaledVal = max(MotorMin, ScaledVal)
    
    # --- MAPPING LOGIC ---
    # The original script mapped Front motors to 0-15 and Back motors to 16-31.
    # We continue this mapping for the first 32 channels of the 192 total.

    if "Front" in address:
        # Front motors map to channel indices 0-15
        if motor_index < 16:
            buffered_array[motor_index] = round(ScaledVal, 3)
            # print(f"Front {motor_index}: {buffered_array[motor_index]}") # Debugging

    elif "Back" in address:
        # Back motors map to channel indices 16-31
        target_index = motor_index + 16
        if target_index < 32: # Ensures we stay within the original motor range
            buffered_array[target_index] = round(ScaledVal, 3)
            # print(f"Back {motor_index}: {buffered_array[target_index]}") # Debugging
            
    # NOTE: Additional custom OSC messages (e.g., /Custom0, /Custom100) 
    # would need new `elif` blocks here to map them to channels 32 through 191.


# Async loop sends motor values after allowing them to be buffered for buffer_length
async def buffer():
    while True:
        global buffered_array
        
        # 1. Scale all 192 buffered float values (0.0-1.0) to 0-4095 integer PWM values
        pwm_values_4095 = [
            # Scale the float (0.0 to 1.0) to int (0 to 4095)
            # We use max(0, min(..., 4095)) for robust clamping
            max(0, min(int(val * PWM_MAX_VALUE), PWM_MAX_VALUE))
            for val in buffered_array
        ]

        # 2. Format as a clean, comma-separated string (must contain exactly 192 values)
        data_to_send = ",".join(map(str, pwm_values_4095[:TOTAL_MOTORS]))

        # 3. Send the raw data packet over standard UDP
        try:
            udp_client_socket.sendto(data_to_send.encode('utf-8'), (VestIP, VestPort))
            # print(f"Sent {len(pwm_values_4095)} values, first: {pwm_values_4095[0]}, last: {pwm_values_4095[-1]}")
        except Exception as e:
            print(f"UDP Send Error: {e}. Check ESP32 IP/Port and Firewall.")

        # 4. Reset buffer for next pass. 
        # Crucial: Reset all 192 slots to 0.0 (fully off)
        buffered_array = [float(0)] * TOTAL_MOTORS
        
        # 5. Wait for the buffer period
        await asyncio.sleep(buffer_length)


dispatcher = Dispatcher()
# Dispatch OSC messages to our motor handler function
# If VRChat sends other addresses, they must be mapped here as well.
dispatcher.map("/avatar/parameters/*", motor_handler)

# OSC Receiver Configuration (VRChat/Local source)
osc_ip = "127.0.0.1" # Standard OSC local loopback address
osc_port = 9001

async def init_main():
    """Initializes the OSC server and runs the main buffer loop."""
    try:
        server = osc_server.AsyncIOOSCUDPServer((osc_ip, osc_port), dispatcher, asyncio.get_event_loop())
        transport, protocol = await server.create_serve_endpoint()
        print(f"OSC Listener started on {osc_ip}:{osc_port}...")
    except Exception as e:
        print(f"Error starting OSC server: {e}. Is port {osc_port} available?")
        # If OSC server fails to start, we still proceed to run the UDP sender
        await asyncio.sleep(2) 
        
    await buffer()  # Enter main UDP sender loop

    if 'server' in locals():
        transport.close() 

# Run the asynchronous main function
try:
    asyncio.run(init_main())
except KeyboardInterrupt:
    print("\nProgram stopped by user.")
except Exception as e:
    print(f"\nAn error occurred in the main loop: {e}")
