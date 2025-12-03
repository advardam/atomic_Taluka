import time
import math
import random
import threading
import json
import serial
from flask import Flask, render_template, jsonify, request
import board
import busio
import spidev
import RPi.GPIO as GPIO
from w1thermsensor import W1ThermSensor
import adafruit_tcs34725

# --- HARDWARE ---
try:
    ser = serial.Serial('/dev/ttyACM0', 115200, timeout=1)
    time.sleep(2)
except:
    ser = None

i2c = busio.I2C(board.SCL, board.SDA)
try:
    color_sensor = adafruit_tcs34725.TCS34725(i2c)
    color_sensor.led = True
    color_sensor.gain = 16
except: color_sensor = None

spi = spidev.SpiDev(); spi.open(0, 0); spi.max_speed_hz = 50000
try: temp_sensor = W1ThermSensor()
except: temp_sensor = None

BUZZER_PIN = 18
GPIO.setmode(GPIO.BCM); GPIO.setup(BUZZER_PIN, GPIO.OUT)

def read_solar():
    adc = spi.xfer2([1, (8 + 0) << 4, 0])
    return ((adc[1] & 3) << 8) + adc[2]

def send_arduino(cmd):
    if ser: ser.write(f"{cmd}\n".encode())

# --- COLOR CARD ---
known_colors = []
try:
    with open('color_card.json', 'r') as f: known_colors = json.load(f)
except: pass

def get_closest_color(r, g, b):
    best = "None"; min_dist = 100000
    for c in known_colors:
        cr, cg, cb = c['rgb']
        dist = math.sqrt((r-cr)**2 + (g-cg)**2 + (b-cb)**2)
        if dist < min_dist: min_dist = dist; best = c['name']
    if min_dist > 120: return "None"
    return best

# --- STATE ---
app = Flask(__name__)
state = {
    "mode": 1,
    "mode2_base": "Hydrogen", # H, Lithium, Sodium
    "mode2_demo": True,
    "mode6_running": False,
    "temp": 0.0, "solar": 0, "photo_current": 0.0,
    "decay_count": 43, "decay_total": 43, "decay_halflife": 10
}

ELEMENTS_18 = {
    "Hydrogen": "1,0,0,0", "Helium": "2,0,0,0", "Lithium": "2,1,0,0", "Beryllium": "2,2,0,0",
    "Boron": "2,3,0,0", "Carbon": "2,4,0,0", "Nitrogen": "2,5,0,0", "Oxygen": "2,6,0,0",
    "Fluorine": "2,7,0,0", "Neon": "2,8,0,0", "Sodium": "2,8,1,0", "Magnesium": "2,8,2,0",
    "Aluminum": "2,8,3,0", "Silicon": "2,8,4,0", "Phosphorus": "2,8,5,0", "Sulfur": "2,8,6,0",
    "Chlorine": "2,8,7,0", "Argon": "2,8,8,0"
}

# --- THREADS ---
def sensor_loop():
    last_color_time = 0
    while True:
        # Temp
        try: state["temp"] = round(temp_sensor.get_temperature(), 1) if temp_sensor else 25.0
        except: pass

        # Solar
        try:
            s = read_solar()
            state["solar"] = s
            state["photo_current"] = round((s / 235.0) * 50.0, 1)
        except: pass

        # Color (Mode 2 Real)
        if state["mode"] == 2 and not state["mode2_demo"] and color_sensor:
            if time.time() - last_color_time > 1.5:
                try:
                    r,g,b = color_sensor.color_rgb_bytes
                    det = get_closest_color(r,g,b)
                    if det != "None":
                        if det == "White": process_transition("Release")
                        else: process_transition(det)
                        last_color_time = time.time()
                except: pass

        # --- LOGIC PER MODE ---
        if state["mode"] == 3: # Heat
            diff = max(0, state["temp"] - 25.0)
            speed = 1.0 + (diff * 1.5)
            send_arduino(f"SPEED:{speed}")
            send_arduino("CONF:2,4,0,0")
            if diff > 1.0: send_arduino("MODE:VIBE_ON"); send_arduino("COLOR:255,0,0") # Red + Jitter
            else: send_arduino("MODE:NORMAL"); send_arduino("COLOR:0,255,0") # Green

        elif state["mode"] == 4: # Photoelectric (Dynamic)
            s = state["solar"]
            # Map 0-235 to roughly 0-43 electrons
            count = int((s / 235.0) * 43)
            # Distribute
            k = min(count, 2); rem = count - k
            l = min(rem, 8); rem = rem - l
            m = min(rem, 12); rem = rem - m
            n = min(rem, 16)
            send_arduino(f"CONF:{k},{l},{m},{n}")
            send_arduino("SPEED:3.0") # Fast flow

        elif state["mode"] == 5: # Band Theory
            if state["solar"] > 180:
                send_arduino("CONF:2,8,0,4"); send_arduino("COLOR:255,200,0")
            else:
                send_arduino("CONF:2,8,4,0"); send_arduino("COLOR:0,0,255")

        time.sleep(0.1)

def decay_loop():
    while True:
        if state["mode"] == 6 and state["mode6_running"]:
            elapsed = 0
            N0 = state["decay_total"]
            
            while state["decay_count"] > 0 and state["mode"] == 6 and state["mode6_running"]:
                time.sleep(0.5) # Update frequently for smooth graph
                elapsed += 0.5
                
                # Decay Formula
                rem = int(N0 * pow(0.5, elapsed / state["decay_halflife"]))
                lost = state["decay_count"] - rem
                state["decay_count"] = rem
                
                # Visuals
                if lost > 0:
                    events = min(lost, 2)
                    for _ in range(events):
                        # Alpha (20%) or Beta (80%)
                        if random.randint(0, 10) > 8:
                            send_arduino("DECAY:ALPHA")
                            GPIO.output(BUZZER_PIN, 1); time.sleep(0.05); GPIO.output(BUZZER_PIN, 0)
                        else:
                            send_arduino("DECAY:BETA")
                            GPIO.output(BUZZER_PIN, 1); time.sleep(0.01); GPIO.output(BUZZER_PIN, 0)
                
                # Update LEDs
                k = min(rem, 2); rx = rem - k
                l = min(rx, 8); rx = rx - l
                m = min(rx, 12); rx = rx - m
                n = min(rx, 16)
                send_arduino(f"CONF:{k},{l},{m},{n}")
        else:
            time.sleep(0.5)

# --- ROUTES ---
@app.route('/')
def index(): return render_template('index.html')

@app.route('/set_mode/<int:m>')
def set_mode(m):
    state["mode"] = m
    send_arduino("MODE:NORMAL"); send_arduino("SPEED:1.0"); send_arduino("COLOR:0,255,255")
    
    if m == 1: send_arduino("COLOR:MULTI")
    if m == 5: send_arduino("MODE:BAND_ON")
    if m == 6:
        state["mode6_running"] = False
        send_arduino("MODE:RADIO_ON"); send_arduino("COLOR:100,255,0")
        state["decay_count"] = 43
        send_arduino("CONF:2,8,12,16") # Full atom

    return "OK"

@app.route('/mode1/load/<element>')
def load_element(element):
    if element in ELEMENTS_18: send_arduino(f"CONF:{ELEMENTS_18[element]}")
    return "OK"

@app.route('/mode2/config', methods=['POST'])
def mode2_config():
    data = request.json
    state["mode2_base"] = data.get("base", "Hydrogen")
    state["mode2_demo"] = data.get("demo", True)
    # Reset Atom
    load_element(state["mode2_base"])
    return "OK"

@app.route('/mode2/transition/<type>')
def mode2_trans(type):
    # Base Configs
    base_map = {"Hydrogen":[1,0,0,0], "Lithium":[2,1,0,0], "Sodium":[2,8,1,0]}
    b = state["mode2_base"]
    
    if type == "Red": # Low Energy
        send_arduino("FLASH:100,0,0") # Just Wobble
    elif type == "Blue": # Med Energy (+1 Shell)
        if b=="Hydrogen": send_arduino("CONF:0,1,0,0")
        if b=="Lithium": send_arduino("CONF:2,0,1,0")
        if b=="Sodium": send_arduino("CONF:2,8,0,1")
    elif type == "Violet": # High Energy (+2 Shells / Max)
        if b=="Hydrogen": send_arduino("CONF:0,0,1,0")
        if b=="Lithium": send_arduino("CONF:2,0,0,1")
        if b=="Sodium": send_arduino("CONF:2,8,0,1") # Max is N anyway
    elif type == "Release": # De-excite
        # Logic: Determine where we are coming FROM to flash correct color
        # This is a simplification, we basically flash specific colors based on target
        if b=="Hydrogen": send_arduino("FLASH:0,0,255") # Blue Flash
        elif b=="Lithium": send_arduino("FLASH:0,255,0") # Green Flash
        elif b=="Sodium": send_arduino("FLASH:255,0,0") # Red Flash
        
        # Reset
        send_arduino(f"CONF:{str(base_map[b]).strip('[]').replace(' ', '')}")
        
    return "OK"

@app.route('/mode6/action/<action>')
def mode6_action(action):
    if action == "start": state["mode6_running"] = True
    if action == "reset": 
        state["mode6_running"] = False; state["decay_count"] = 43
        send_arduino("CONF:2,8,12,16")
    return "OK"

@app.route('/mode6/set_halflife/<int:val>')
def set_halflife(val): state["decay_halflife"] = val; return "OK"

@app.route('/get_data')
def get_data(): return jsonify(state)

t1 = threading.Thread(target=sensor_loop); t1.daemon = True; t1.start()
t2 = threading.Thread(target=decay_loop); t2.daemon = True; t2.start()

if __name__ == '__main__': app.run(host='0.0.0.0', port=5000)