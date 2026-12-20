"""ArUco / AprilTag detection on RUA camera frames, plus the detect_tags model tool."""

import json

import cv2
import numpy as np

FAMILIES = {
    "aruco_4x4_50": cv2.aruco.DICT_4X4_50,
    "aruco_5x5_50": cv2.aruco.DICT_5X5_50,
    "aruco_6x6_50": cv2.aruco.DICT_6X6_50,
    "16h5": cv2.aruco.DICT_APRILTAG_16h5,
    "25h9": cv2.aruco.DICT_APRILTAG_25h9,
    "36h10": cv2.aruco.DICT_APRILTAG_36h10,
    "36h11": cv2.aruco.DICT_APRILTAG_36h11,
}

TOOL_NAME = "detect_tags"


class TagDetector:
    def __init__(
        self,
        family: str,
        tag_ids: list[int] = (),
        ignore_ids: list[int] = (),
        labels: dict[int, str] | None = None,
        categories: dict[int, str] | None = None,
    ) -> None:
        parameters = cv2.aruco.DetectorParameters()
        parameters.cornerRefinementMethod = (
            cv2.aruco.CORNER_REFINE_SUBPIX if family.startswith("aruco") else cv2.aruco.CORNER_REFINE_APRILTAG
        )
        dictionary = cv2.aruco.getPredefinedDictionary(FAMILIES[family])
        self.detector = cv2.aruco.ArucoDetector(dictionary, parameters)
        self.tag_ids = set(tag_ids)
        self.ignore_ids = set(ignore_ids)
        self.labels = labels or {}
        self.categories = categories or {}

    def counts(self, tag_id: int) -> bool:
        return (not self.tag_ids or tag_id in self.tag_ids) and tag_id not in self.ignore_ids

    def detect(self, jpeg: bytes) -> dict:
        """Return the counted tags in one JPEG frame."""
        image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_GRAYSCALE)
        if image is None:
            raise ValueError("Camera frame is not a decodable JPEG")
        height, width = image.shape
        corners, ids, _ = self.detector.detectMarkers(image)
        found = []
        for points, tag_id in zip(corners, [] if ids is None else ids.ravel().tolist()):
            if not self.counts(tag_id):
                continue
            points = points.reshape(4, 2)
            center = points.mean(axis=0)
            sides = np.linalg.norm(points - np.roll(points, 1, axis=0), axis=1)
            found.append(
                {
                    "id": tag_id,
                    "item": self.labels.get(tag_id, "unknown"),
                    "category": self.categories.get(tag_id, "uncategorized"),
                    # Pixels, (0, 0) at the top left. Larger side_px means closer.
                    "center_px": [round(float(v), 1) for v in center],
                    "corners_px": [[round(float(x), 1), round(float(y), 1)] for x, y in points],
                    "side_px": round(float(sides.mean()), 1),
                }
            )
        return {"image_size_px": [width, height], "tags": found}

    async def detect_camera(self, server, camera: str) -> dict:
        """Detect on a fresh frame. Errors are returned, not raised, so the model can see them."""
        try:
            frame = await server.camera_jpeg(camera)
            return {"camera": camera, **self.detect(frame.jpeg)}
        except Exception as error:
            return {"camera": camera, "error": str(error)}


    async def scan(self, server, cameras: list[str]) -> dict:
        """Detect on every camera. Also lists labelled items whose tag no camera sees."""
        per_camera = [await self.detect_camera(server, camera) for camera in cameras]
        seen = {tag["id"] for result in per_camera for tag in result.get("tags", [])}
        not_seen = [
            {"id": tag_id, "item": item, "category": self.categories.get(tag_id, "uncategorized")}
            for tag_id, item in sorted(self.labels.items())
            if self.counts(tag_id) and tag_id not in seen
        ]
        return {"cameras": per_camera, "not_seen": not_seen}


def tool_spec(cameras: list[str]) -> dict:
    """OpenAI Responses function tool for detect_tags."""
    return {
        "type": "function",
        "name": TOOL_NAME,
        "description": (
            "Run a deterministic ArUco tag detector on fresh camera frames. "
            "Use this, not your own reading of the image, to decide whether a tag is visible. "
            "Returns each tag's ID, item, category, and pixel center, corners and size. "
            "Without a camera it checks every camera and also returns not_seen: "
            "known items whose tag no camera can see."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "camera": {"type": "string", "enum": cameras, "description": "One camera to check. Omit for all."}
            },
            "additionalProperties": False,
        },
        "strict": False,
    }


async def run_tool(server, detector: TagDetector, arguments: object, cameras: list[str]) -> str:
    """Execute one detect_tags call and return its JSON text for the model."""
    camera = arguments.get("camera") if isinstance(arguments, dict) else None
    if camera:
        return json.dumps(await detector.detect_camera(server, camera))
    return json.dumps(await detector.scan(server, cameras))
