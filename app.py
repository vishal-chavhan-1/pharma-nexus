"""Run Pharma Nexus locally:  python app.py

For production, serve the `app` object with a WSGI server, for example:
    gunicorn app:app
"""
import os

from dotenv import load_dotenv

load_dotenv()

from pharma_nexus import create_app  # noqa: E402

app = create_app()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")),
            debug=os.environ.get("FLASK_DEBUG") == "1")
