import argparse
import subprocess
from pathlib import Path

import cv2
import mediapipe as mp
import numpy as np

# Contorno externo do rosto (não inclui cabelo e orelhas).
FACE_OVAL = [
    10, 338, 297, 332, 284, 251, 389, 356, 454,
    323, 361, 288, 397, 365, 379, 378, 400, 377,
    152, 148, 176, 149, 150, 136, 172, 58, 132,
    93, 234, 127, 162, 21, 54, 103, 67, 109,
]


def process_video(source: str, destination: str, model: str) -> None:
    cap = cv2.VideoCapture(source)
    if not cap.isOpened():
        raise FileNotFoundError(f"Não foi possível abrir o vídeo: {source}")

    fps = cap.get(cv2.CAP_PROP_FPS)
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    if fps <= 0 or width <= 0 or height <= 0:
        raise ValueError("Não foi possível determinar o FPS ou a resolução do vídeo")

    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-pix_fmt", "bgra", "-s", f"{width}x{height}",
        "-r", str(fps), "-i", "pipe:0", "-i", source,
        "-map", "0:v:0", "-map", "1:a?",
        "-c:v", "prores_ks", "-profile:v", "4",
        "-pix_fmt", "yuva444p10le", "-alpha_bits", "16",
        "-c:a", "aac", "-shortest", destination,
    ]
    options = mp.tasks.vision.FaceLandmarkerOptions(
        base_options=mp.tasks.BaseOptions(model_asset_path=model),
        running_mode=mp.tasks.vision.RunningMode.VIDEO,
        num_faces=1,
    )

    try:
        with mp.tasks.vision.FaceLandmarker.create_from_options(options) as detector:
            with subprocess.Popen(command, stdin=subprocess.PIPE) as encoder:
                i = 0
                while True:
                    ok, frame = cap.read()
                    if not ok:
                        break
                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    result = detector.detect_for_video(
                        mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb),
                        int(i * 1000 / fps),
                    )

                    alpha = np.zeros((height, width), dtype=np.uint8)
                    if result.face_landmarks:
                        landmarks = result.face_landmarks[0]
                        polygon = np.array([
                            [int(landmarks[k].x * width), int(landmarks[k].y * height)]
                            for k in FACE_OVAL
                        ], dtype=np.int32)
                        cv2.fillPoly(alpha, [polygon], 255)
                        alpha = cv2.GaussianBlur(alpha, (11, 11), 0)

                    bgra = cv2.cvtColor(frame, cv2.COLOR_BGR2BGRA)
                    bgra[:, :, 3] = alpha
                    encoder.stdin.write(bgra.tobytes())
                    i += 1

                encoder.stdin.close()
                if encoder.wait() != 0:
                    raise RuntimeError("FFmpeg falhou ao gerar o vídeo")
    finally:
        cap.release()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Recorta apenas o rosto com transparência")
    parser.add_argument("input", help="Vídeo de entrada")
    parser.add_argument("output", help="Vídeo MOV com transparência")
    parser.add_argument("--model", default="face_landmarker.task")
    args = parser.parse_args()
    if Path(args.input).resolve() == Path(args.output).resolve():
        parser.error("A saída deve ser diferente do arquivo de entrada")
    process_video(args.input, args.output, args.model)
