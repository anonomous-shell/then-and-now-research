"""
Face detection and face embeddings (OpenCV YuNet + SFace).

Both models run locally on the CPU; nothing is sent anywhere. If the
model files are missing (run backend/setup_models.py) face checks are
simply skipped and identity falls back to metadata.
"""

import os
import threading

import numpy as np

from config import MODELS_DIR


DETECTOR_FILE = os.path.join(MODELS_DIR, "face_detection_yunet_2023mar.onnx")
RECOGNIZER_FILE = os.path.join(MODELS_DIR, "face_recognition_sface_2021dec.onnx")

# Smaller faces give unreliable embeddings; they count as "no face".
MIN_FACE_PIXELS = 36

# A mismatch only counts on a face at least this wide (thumbnail pixels);
# tiny faces can still confirm a match but never remove an image.
MIN_FACE_TO_REJECT = 48

# Thumbnails are small; upscaling helps the detector find faces.
UPSCALE_BELOW = 360

# SFace cosine similarity: >= MATCH is the same person (OpenCV's
# recommended threshold); < DIFFERENT is confidently someone else.
MATCH = 0.363
DIFFERENT = 0.22

EMBEDDING_SIZE = 128

_lock = threading.Lock()
_models = {}


def available():
    return os.path.exists(DETECTOR_FILE) and os.path.exists(RECOGNIZER_FILE)


def _load():

    if "detector" not in _models:

        import cv2

        _models["detector"] = cv2.FaceDetectorYN.create(
            DETECTOR_FILE, "", (320, 320), 0.8, 0.3, 50
        )
        _models["recognizer"] = cv2.FaceRecognizerSF.create(RECOGNIZER_FILE, "")

    return _models["detector"], _models["recognizer"]


def embed_faces(image_bgr):
    """
    Embeddings for every usable face in a BGR image, as an
    (N, 128) float32 array of unit vectors (N may be 0), plus each
    face's width in the image's own pixels.
    """

    import cv2

    if not available() or image_bgr is None:
        return np.zeros((0, EMBEDDING_SIZE), dtype=np.float32), []

    height, width = image_bgr.shape[:2]

    scale = 1.0

    if max(height, width) < UPSCALE_BELOW:
        scale = UPSCALE_BELOW / max(height, width)
        image_bgr = cv2.resize(image_bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        height, width = image_bgr.shape[:2]

    embeddings = []
    sizes = []

    # OpenCV DNN objects are not thread-safe.
    with _lock:

        detector, recognizer = _load()

        detector.setInputSize((width, height))

        _, faces = detector.detect(image_bgr)

        for face in faces if faces is not None else []:

            size = float(min(face[2], face[3]) / scale)

            if size < MIN_FACE_PIXELS / 2:
                continue

            aligned = recognizer.alignCrop(image_bgr, face)
            feature = recognizer.feature(aligned).flatten().astype(np.float32)

            norm = np.linalg.norm(feature)

            if norm > 0:
                embeddings.append(feature / norm)
                sizes.append(round(size))

    if not embeddings:
        return np.zeros((0, EMBEDDING_SIZE), dtype=np.float32), []

    return np.vstack(embeddings), sizes


def to_blob(embeddings):
    return embeddings.astype(np.float32).tobytes()


def from_blob(blob):

    if not blob:
        return np.zeros((0, EMBEDDING_SIZE), dtype=np.float32)

    return np.frombuffer(blob, dtype=np.float32).reshape(-1, EMBEDDING_SIZE)


def best_similarity(faces, reference):
    """Highest cosine similarity between any face and any reference face."""

    if len(faces) == 0 or len(reference) == 0:
        return None

    return float(np.max(faces @ reference.T))
