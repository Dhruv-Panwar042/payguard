import os
from dotenv import load_dotenv
from google import genai

load_dotenv()
client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))

print("Models available to your key:")
for m in client.models.list():
    actions = getattr(m, "supported_actions", None) or []
    if "generateContent" in actions:
        print("  ", m.name)

model = os.getenv("GEMINI_MODEL")
if model:
    response = client.models.generate_content(
        model=model, contents="Reply with the single word: ready"
    )
    print("\nTest call to", model, "->", response.text)
else:
    print("\nGEMINI_MODEL is empty. Pick a flash model from the list above.")