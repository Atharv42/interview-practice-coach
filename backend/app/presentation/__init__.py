"""Professional presentation & non-verbal communication (WP9).

The browser analyses the camera locally (MediaPipe Tasks Vision, lazy-loaded, off by default)
and sends only short time-windowed observations: head orientation, framing, stability and hand
visibility/movement, each with tracking quality. Nothing is sent or stored without an active,
versioned consent record. Video frames never leave the browser. These observations are
descriptive coaching aids: they are never combined with, and never change, semantic or rubric
scores, and nothing here estimates eye gaze, emotion, confidence or personality.
"""
