# KriyaVaani

Manufacturing speaks. AI acts.

Multilingual voice-to-resolution agent for industrial incidents. Build with Google Gemini hackathon prototype.

## Run locally
```sh
cd backend
python -m venv .venv
# Activate the virtual environment for your OS
pip install -r requirements.txt
uvicorn main:app --reload
```
Open http://localhost:8000/docs. The current backend uses synthetic, in-memory data and has no authentication. Do not expose it publicly. Gemini Live, Firestore, identity checks and cloud deployment are planned, not implemented. No physical machine control.

Never commit credentials, real factory data or audio recordings.
