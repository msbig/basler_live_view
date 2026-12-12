"""IDE entry point. Set MOCK=True to run without physical camera."""
import os
import uvicorn

MOCK = False

if __name__ == "__main__":
    if MOCK:
        os.environ["CAMERA_MOCK"] = "1"
    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, workers=1)
