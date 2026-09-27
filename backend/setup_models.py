"""
Fetch the two OpenCV face models used by identity verification.

    python backend/setup_models.py

Both come from the official OpenCV model zoo. Without them the app
still runs, but identity checks fall back to title/URL matching only.
"""

import os
import sys

import requests

from config import MODELS_DIR


MODELS = {
    "face_detection_yunet_2023mar.onnx": (
        "https://github.com/opencv/opencv_zoo/raw/main/models/"
        "face_detection_yunet/face_detection_yunet_2023mar.onnx"
    ),
    "face_recognition_sface_2021dec.onnx": (
        "https://github.com/opencv/opencv_zoo/raw/main/models/"
        "face_recognition_sface/face_recognition_sface_2021dec.onnx"
    )
}


def main():

    os.makedirs(MODELS_DIR, exist_ok=True)

    for filename, url in MODELS.items():

        path = os.path.join(MODELS_DIR, filename)

        if os.path.exists(path) and os.path.getsize(path) > 100_000:
            print("already present:", filename)
            continue

        print("downloading:", filename)

        response = requests.get(url, timeout=120)
        response.raise_for_status()

        # Git LFS pointer files are tiny text files, not models.
        if len(response.content) < 100_000:
            sys.exit(f"{filename}: download looks wrong ({len(response.content)} bytes)")

        with open(path, "wb") as file:
            file.write(response.content)

        print(f"  saved {len(response.content) / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
