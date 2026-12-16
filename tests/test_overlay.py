import threading
import time

from src.control.risk import ActionRequest, RiskAssessment, RiskLevel
from src.grounding.som import UIElement
from src.overlay.hud import (
    HighlightAnnotation,
    OverlayController,
    filter_active_annotations,
    physical_to_canvas_rect,
)


def test_physical_to_canvas_rect():
    assert physical_to_canvas_rect((100, 200, 300, 350)) == (100, 200, 300, 350)
    assert physical_to_canvas_rect((300, 150, 450, 225), origin=(100, 50)) == (200, 100, 350, 175)
    # Degenerate zero-size box gets minimum visible thickness
    assert physical_to_canvas_rect((50, 50, 50, 50)) == (50, 50, 54, 54)


def test_filter_active_annotations():
    anns = [
        HighlightAnnotation((0, 0, 10, 10), "expired", expires_at=10.0),
        HighlightAnnotation((0, 0, 10, 10), "active", expires_at=25.0),
        HighlightAnnotation((0, 0, 10, 10), "persistent", expires_at=0.0),
    ]
    active = filter_active_annotations(anns, now=15.0)
    assert [a.label for a in active] == ["active", "persistent"]


def test_overlay_controller_approval_callback_resolves_from_worker():
    controller = OverlayController(timeout_sec=5, hidden=True)
    results: list[bool] = []

    req = ActionRequest(action="click_element", element_id=1, reason="test")
    assessment = RiskAssessment(level=RiskLevel.CONFIRM, reason="High-impact click")
    target = UIElement(1, "ButtonControl", "Send", (10, 10, 80, 40), (45, 25))

    def worker() -> None:
        results.append(controller.approval_callback(req, assessment, target))

    try:
        t = threading.Thread(target=worker, daemon=True)
        t.start()

        for _ in range(40):
            controller.process_events()
            if controller.popup.is_visible:
                controller.popup._finish(True)
                break
            time.sleep(0.02)

        t.join(timeout=3.0)
        assert results == [True]
    finally:
        controller.destroy()