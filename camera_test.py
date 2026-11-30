import time
import cv2
import torch
from ultralytics import YOLO


def get_gpu_mem_mb() -> float:
    if not torch.cuda.is_available():
        return 0.0
    return torch.cuda.memory_allocated(0) / (1024 * 1024)


def main():
    model_path = "yolo11n.pt"
    sources = {
        "CAM-1": "videos/1887-151131664_medium.mp4",
        "CAM-2": "videos/6387-191695740_medium.mp4",
    }

    # Load the model once outside the loop
    model = YOLO(model_path)
    device = 0 if torch.cuda.is_available() else "cpu"

    caps = {cam_id: cv2.VideoCapture(path) for cam_id, path in sources.items()}
    for cam_id, cap in caps.items():
        if not cap.isOpened():
            raise RuntimeError(f"Could not open video for {cam_id}: {sources[cam_id]}")

    frame_count = 0
    start_time = time.perf_counter()

    try:
        while True:
            any_frame = False

            for cam_id, cap in caps.items():
                ret, frame = cap.read()
                if not ret:
                    continue
                any_frame = True

                # Class 0 in COCO is 'person'
                results = model.predict(
                    source=frame,
                    classes=[0],
                    device=device,
                    verbose=False,
                )

                annotated = results[0].plot()
                person_count = len(results[0].boxes)

                cv2.putText(
                    annotated,
                    f"{cam_id} | People: {person_count}",
                    (15, 30),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.8,
                    (0, 255, 0),
                    2,
                )
                cv2.imshow(cam_id, annotated)
                frame_count += 1

            if not any_frame:
                break

            elapsed = time.perf_counter() - start_time
            if frame_count > 0 and elapsed > 0 and frame_count % 20 == 0:
                fps = frame_count / elapsed
                gpu_mem = get_gpu_mem_mb()
                print(f"Frames: {frame_count} | Avg FPS: {fps:.2f} | GPU Alloc: {gpu_mem:.1f} MB")

            # Press 'q' in any OpenCV window to stop early
            if cv2.waitKey(1) & 0xFF == ord("q"):
                break
    finally:
        for cap in caps.values():
            cap.release()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    main()