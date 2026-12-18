import requests
import threading

URL = "http://127.0.0.1:8000/payments"

payload = {
    "idempotency_key": "race-test-001",
    "from_account_id": 1,
    "to_account_id": 2,
    "amount": 10.00,
    "description": "Race condition test"
}

results = []

def send_request():
    response = requests.post(URL, json=payload)
    results.append(response.json())

threads = [threading.Thread(target=send_request) for _ in range(2)]

for t in threads:
    t.start()

for t in threads:
    t.join()

print("Result 1:", results[0])
print("Result 2:", results[1])