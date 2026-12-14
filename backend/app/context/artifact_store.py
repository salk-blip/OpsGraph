import re
from pathlib import Path
from uuid import uuid4


class ArtifactStore:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def save(self, raw: str | bytes) -> str:
        key = uuid4().hex
        with (self.root / key).open("xb") as file:
            file.write(raw.encode() if isinstance(raw, str) else raw)
        return key

    def path(self, artifact_id: str) -> Path:
        if not re.fullmatch("[0-9a-f]{32}", artifact_id):
            raise ValueError("Invalid artifact ID")
        path = self.root / artifact_id
        if path.is_symlink() or not path.is_file():
            raise FileNotFoundError(artifact_id)
        return path

    def load(self, artifact_id: str) -> bytes:
        return self.path(artifact_id).read_bytes()
