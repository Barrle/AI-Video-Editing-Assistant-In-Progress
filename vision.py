
import cv2
import torch
import json
from pathlib import Path
from ultralytics import YOLO


class VideoAnalyzer:

    def __init__(self):
        print("Loading YOLO model...")

        self.model = YOLO("yolo11n.pt")

        self.device = 0 if torch.cuda.is_available() else "cpu"

        print("Model loaded successfully.")
        print("Device:", "NVIDIA GPU" if self.device == 0 else "CPU")

    def analyze_video(self, video_path, interval=1.0, confidence=0.35):

        video_path = Path(video_path)

        if not video_path.exists():
            raise FileNotFoundError(f"Video not found: {video_path}")

        if interval <= 0:
            raise ValueError("Interval must be greater than zero.")

        if not 0 <= confidence <= 1:
            raise ValueError("Confidence must be between 0 and 1.")

        cap = cv2.VideoCapture(str(video_path))

        if not cap.isOpened():
            raise RuntimeError("Could not open video.")

        fps = cap.get(cv2.CAP_PROP_FPS)
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))

        if fps <= 0:
            cap.release()
            raise RuntimeError("Could not read video FPS.")

        frame_step = max(1, round(fps * interval))

        detections = []
        frame_index = 0

        try:
            while True:

                success, frame = cap.read()

                if not success:
                    break

                if frame_index % frame_step == 0:

                    timestamp = frame_index / fps

                    results = self.model.predict(
                        frame,
                        conf=confidence,
                        device=self.device,
                        verbose=False
                    )

                    result = results[0]

                    if result.boxes is not None:

                        for box in result.boxes:

                            class_id = int(box.cls.item())
                            label = result.names[class_id]
                            score = float(box.conf.item())

                            x1, y1, x2, y2 = [
                                round(float(v), 2)
                                for v in box.xyxy[0].tolist()
                            ]

                            detections.append({
                                "timestamp": round(timestamp, 3),
                                "label": label,
                                "confidence": round(score, 4),
                                "bounding_box": {
                                    "x1": x1,
                                    "y1": y1,
                                    "x2": x2,
                                    "y2": y2
                                }
                            })

                frame_index += 1

                if frame_index % 100 == 0:
                    progress = frame_index / max(total_frames, 1) * 100
                    print(f"Progress: {min(progress, 100):.1f}%")

        finally:
            cap.release()

        summary = {}

        for item in detections:
            label = item["label"]
            summary[label] = summary.get(label, 0) + 1

        report = {
            "video": str(video_path.resolve()),
            "device": "GPU" if self.device == 0 else "CPU",
            "total_frames": total_frames,
            "sample_interval": interval,
            "object_summary": summary,
            "detections": detections
        }

        return report

    def save_report(self, report, output="vision_results.json"):

        with open(output, "w", encoding="utf-8") as file:
            json.dump(report, file, indent=4)

        print("Report saved:", output)


if __name__ == "__main__":

    analyzer = VideoAnalyzer()

    video = input("Enter video file path: ").strip().strip('"')

    report = analyzer.analyze_video(
        video_path=video,
        interval=1.0,
        confidence=0.35
    )

    analyzer.save_report(report)

    print("\nDetection Summary:")

    for label, count in report["object_summary"].items():
        print(f"{label}: {count}")

    print("\nAnalysis complete!")
