import time
from decider import route

TESTS = [
    ("Write an email to my professor asking for a lab extension", "email"),
    ("Draft a mail to HR about my internship dates", "email"),
    ("Send mom a WhatsApp saying I will be home late", "whatsapp"),
    ("Message Rahul on WhatsApp to bring the ESP32", "whatsapp"),
    ("Search for the best I2S microphone modules for ESP32", "search"),
    ("Google how to configure KiCad 3D export", "search"),
    ("What is new in my inbox today?", "inbox"),
    ("Check my calendar for tomorrow and tell me which emails need a reply", "inbox"),
    ("Make a hologram of a robotic arm with three servos", "hologram"),
    ("Explode the hologram view so I can see inside", "hologram"),
    ("Tell me a joke about op-amps", "chat"),
    ("Explain how a Kalman filter works", "chat"),
]

correct = 0
times = []

for phrase, expected in TESTS:
    t0 = time.perf_counter()
    pred, conf = route(phrase)
    ms = (time.perf_counter() - t0) * 1000
    times.append(ms)
    ok = pred == expected
    correct += int(ok)
    mark = "PASS" if ok else "MISS"
    print(f"[{mark}] {ms:6.1f} ms | pred={pred:<8} exp={expected:<8} | {phrase}")

avg_warm = sum(times[1:]) / max(len(times) - 1, 1)
print(f"\nScore: {correct}/{len(TESTS)} | Avg warm latency: {avg_warm:.1f} ms")
