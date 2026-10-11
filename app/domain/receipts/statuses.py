from enum import StrEnum


class UploadStatus(StrEnum):
    # Single state today. A PENDING_SCAN state is expected once malware scanning lands (FR-001).
    STORED = "STORED"
