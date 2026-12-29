"""桌宠：心情与物理（纯逻辑），控制器按设置起停、把事件变成反应。"""

from __future__ import annotations

import random
from types import SimpleNamespace

import pytest

from lcsay import pet_brain
from lcsay.pet_brain import Area, Obstacle, PetBrain

AREA = Area(0, 0, 1800, 900)


def brain(**kw) -> PetBrain:
    made = PetBrain(0.0, random.Random(1))
    for key, value in kw.items():
        setattr(made, key, value)
    return made


def run(b: PetBrain, start: float, seconds: float, area: Area = AREA) -> float:
    now = start
    while now < start + seconds:
        now += 0.033
        b.tick(now, 0.033, area)
    return now


def test_dropped_from_the_air_lands_on_the_floor():
    b = brain(x=500.0, y=100.0, wander=False)
    run(b, 0.0, 3.0)
    assert b.y == AREA.bottom and not b.airborne


def test_without_gravity_it_stays_where_dropped():
    b = brain(gravity=False, wander=False)
    b.drag_start(0.0)
    b.drag_to(300.0, 200.0)
    b.drag_end(0.1, still=True)
    run(b, 0.1, 2.0)
    assert (b.x, b.y) == (300.0, 200.0)


def test_a_throw_stays_inside_the_screen():
    b = brain(x=1700.0, y=300.0, wander=False)
    b.vx, b.vy = 900.0, -900.0
    now = 0.0
    for _ in range(200):
        now += 0.033
        b.tick(now, 0.033, AREA)
        assert AREA.left <= b.x <= AREA.right and AREA.top <= b.y <= AREA.bottom
    assert b.y == AREA.bottom


def test_wanders_when_idle_but_not_while_listening():
    b = brain(x=900.0, y=900.0)
    run(b, 0.0, 60.0)
    assert b.x != 900.0
    still = brain(x=900.0, y=900.0)
    still.set_mic(True, 0.0)
    run(still, 0.0, 60.0)
    assert still.x == 900.0


@pytest.mark.parametrize("act, mood", [
    (lambda b: b.caption(0.0), "listening"),
    (lambda b: b.caption(0.0, final=True), "thinking"),
    (lambda b: b.translated(0.0, "mic"), "said"),
    (lambda b: b.translated(0.0, "speaker"), "heard"),
    (lambda b: b.error(0.0), "error"),
    (lambda b: b.pet(0.0), "petted"),
    (lambda b: b.cheer(0.0), "cheer"),
])
def test_events_set_the_mood_then_wear_off(act, mood):
    b = brain(gravity=False)
    act(b)
    assert b.mood(0.1) == mood
    assert b.mood(30.0) == "idle"


def test_falls_asleep_and_wakes_up():
    b = brain(wander=False)
    late = pet_brain.SLEEP_AFTER_S + 1
    assert b.mood(late) == "sleeping" and b.pose(late).zzz >= 0
    b.set_mic(True, late)
    assert b.mood(late) == "listening" and b.pose(late).glow > 0
    b.set_mic(False, late)
    assert b.mood(late + 1) == "idle"
    b.sleep_now(late + 2)
    assert b.mood(late + 2) == "sleeping"


def test_stroking_needs_back_and_forth():
    pytest.importorskip("PySide6")
    from lcsay.ui.pet.window import StrokeDetector

    straight = StrokeDetector()
    assert not any(straight.move(x, x / 1000) for x in range(0, 400, 10))
    rubbing = StrokeDetector()
    xs = [0, 20, 40, 20, 0, 20, 40, 20, 0, 20]
    assert any(rubbing.move(x, i * 0.05) for i, x in enumerate(xs))


def controller(qtbot, tmp_path, monkeypatch, **settings):
    pytest.importorskip("PySide6")
    from lcsay.settings import Settings
    from lcsay.ui.context import AppContext
    from lcsay.ui.pet import controller as module

    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    monkeypatch.setattr(module, "fullscreen_busy", lambda: False)
    ctx = AppContext(Settings(**settings))
    made = module.PetController(ctx, parent=ctx)
    return ctx, made


def test_off_by_default_makes_no_window(qtbot, tmp_path, monkeypatch):
    _ctx, pet = controller(qtbot, tmp_path, monkeypatch)
    pet.sync()
    assert pet.window is None


def test_translation_shows_in_the_bubble(qtbot, tmp_path, monkeypatch):
    ctx, pet = controller(qtbot, tmp_path, monkeypatch, pet_enabled=True,
                          pet_bubble_speaker=True)
    pet.sync()
    try:
        pet._on_event("published", {"channel": "speaker", "src": "こんばんは", "dst": "晚上好"})
        assert not pet.bubble.isHidden() and pet.bubble.text == "晚上好 (こんばんは)"
        assert pet.brain.mood(pet.clock()) in ("heard", "falling")
        pet.tick()
        ctx.settings.pet_bubble = False
        pet.sync()
        assert pet.bubble.isHidden()
    finally:
        pet.close()


def test_my_bubble_is_exactly_what_vrchat_shows(qtbot, tmp_path, monkeypatch):
    _ctx, pet = controller(qtbot, tmp_path, monkeypatch, pet_enabled=True)
    pet.sync()
    try:
        sent = "Hello (你好)"
        box = {"address": "/chatbox/input", "args": [sent, True]}
        pet._on_event("published", {"channel": "mic", "src": "你好", "dst": "Hello",
                                    "chatbox": [box]})
        assert pet.bubble.text == sent and pet.bubble.sub == ""
        pet._on_event("chatbox_live", {"text": "Bye (再见"})     # 边说边翻时 VRChat 里的那串
        assert pet.bubble.text == "Bye (再见"
        pet._on_event("error", {"message": "翻译失败，改发原文"})    # 报错不进话泡
        assert pet.bubble.text == "Bye (再见"
    finally:
        pet.close()


def test_bubble_shows_a_full_length_vrchat_message(qtbot):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFontMetrics

    from lcsay.ui.pet.window import PetBubble
    from lcsay.ui.vr import pet as vr_pet

    bubble = PetBubble()
    qtbot.addWidget(bubble)
    flags = Qt.TextFlag.TextWordWrap
    for text in ("字" * 144, "\n".join(["一行十五个字一行十五个字一行"] * 9), "hello world " * 12):
        bubble.show_text(text)
        assert bubble.text == text.strip()                      # 一个字都不少
        room = bubble.width() - 2 * bubble.PAD
        need = QFontMetrics(bubble._fonts()[0]).boundingRect(0, 0, room, 10000, flags, bubble.text)
        assert bubble.height() >= need.height() + 2 * bubble.PAD + bubble.TAIL
        assert bubble.width() <= vr_pet.CANVAS_W and bubble.height() <= vr_pet.BUBBLE_H
    bubble.show_text("字" * 200)                                 # 别人说的长句：到 144 个字为止
    assert len(bubble.text) == 144 and bubble.text.endswith("…")


def test_bubble_extras_are_opt_in(qtbot, tmp_path, monkeypatch):
    ctx, pet = controller(qtbot, tmp_path, monkeypatch, pet_enabled=True)
    pet.sync()
    try:
        pet._on_event("published", {"channel": "speaker", "src": "hi", "dst": "嗨"})
        pet._on_event("error", {"message": "出错了"})
        assert pet.bubble.isHidden()                     # 默认只有自己发出去的话
        ctx.settings.pet_bubble_speaker = True
        pet._on_event("published", {"channel": "speaker", "src": "hi", "dst": "嗨"})
        assert pet.bubble.text == "嗨 (hi)"
        ctx.settings.pet_bubble_errors = True
        pet._on_event("error", {"message": "出错了"})
        assert pet.bubble.text == "出错了"
    finally:
        pet.close()


def test_milestone_cheers(qtbot, tmp_path, monkeypatch):
    _ctx, pet = controller(qtbot, tmp_path, monkeypatch, pet_enabled=True)
    pet.sync()
    try:
        for n in range(50):
            pet._on_event("published", {"dst": str(n), "src": "x"})
        assert pet.brain.active("cheer", pet.clock()) and pet.bubble.text == "49"   # 庆祝只做动作
    finally:
        pet.close()


def test_menu_turns_it_off_and_position_is_remembered(qtbot, tmp_path, monkeypatch):
    ctx, pet = controller(qtbot, tmp_path, monkeypatch, pet_enabled=True, pet_gravity=False)
    pet.sync()
    pet._drag_start()
    pet._drag(120, 90)
    pet._drag_end()
    pet.tick()
    pet.tick()
    assert (ctx.settings.pet_x, ctx.settings.pet_y) == (120, 90)
    menu = pet.build_menu()
    menu.actions()[-1].trigger()
    assert not ctx.settings.pet_enabled and pet.window is None


def test_preview_cycles_every_mood(qtbot):
    pytest.importorskip("PySide6")
    from lcsay.ui.pages.pet import PetPreview

    preview = PetPreview()
    qtbot.addWidget(preview)
    seen = [preview.next_mood() for _ in PetPreview.SHOW]
    assert seen == list(PetPreview.SHOW)
    preview.grab()


def test_saving_while_quitting_does_not_bring_it_back(qtbot, tmp_path, monkeypatch):
    ctx, pet = controller(qtbot, tmp_path, monkeypatch, pet_enabled=True)
    pet.sync()
    pet.close()
    ctx.save_now()                                  # 退出流程：收完桌宠才存盘
    assert pet.window is None


def test_a_poke_hops_with_a_wink_not_a_scare():
    b = brain(x=100.0, y=900.0, wander=False)
    b.poke(0.0)
    assert b.vy < 0 and b.mood(0.05) == "poked" and b.pose(0.05).eyes == "wink"


def test_a_spot_on_a_screen_left_of_the_primary_is_remembered(qtbot, tmp_path, monkeypatch):
    _ctx, pet = controller(qtbot, tmp_path, monkeypatch, pet_enabled=True,
                           pet_x=-900, pet_y=300, pet_gravity=False)
    from lcsay.ui.pet import controller as module

    monkeypatch.setattr(module.QGuiApplication, "screenAt", staticmethod(
        lambda _p: module.QGuiApplication.primaryScreen()))
    monkeypatch.setattr(module.PetController, "_area",
                        lambda self: pet_brain.Area(-1920, 0, -200, 900))
    pet.sync()
    try:
        assert (pet.brain.x, pet.brain.y) == (-900.0, 300.0)
    finally:
        pet.close()


def thrown(b: PetBrain, dx: float, dy: float) -> None:
    """手按每帧挪 (dx, dy) 甩出去。"""
    b.drag_start(0.0)
    for _ in range(8):
        b.drag_to(b.x + dx, b.y + dy, 0.016)
    b.drag_end(0.13)


def test_a_throw_keeps_going_and_bounces_off_the_wall():
    b = brain(x=900.0, y=300.0, wander=False, gravity=False, inertia=1.0)
    thrown(b, 30.0, 0.0)
    assert b.vx > 1500
    xs = []
    now = 0.2
    for _ in range(40):
        now += 0.016
        b.tick(now, 0.016, AREA)
        xs.append(b.x)
    assert AREA.right - 40 < max(xs) <= AREA.right and xs[-1] < max(xs) and b.vx < 0


def test_bounce_setting_decides_how_much_it_comes_back():
    def rebound(bounce: float) -> float:
        b = brain(x=500.0, y=0.0, wander=False, bounce=bounce)
        lowest, back = 0.0, 0.0
        now = 0.0
        for _ in range(240):
            now += 0.016
            b.tick(now, 0.016, AREA)
            if b.y >= AREA.bottom - 0.5:
                lowest = 1.0
            elif lowest:
                back = max(back, AREA.bottom - b.y)
        return back

    assert rebound(0.0) == 0.0
    assert rebound(0.9) > rebound(0.4) > 0.0


def window(left, top, right, bottom, key=1):
    return Obstacle(key, left, top, right, bottom)


def test_it_lands_and_walks_on_a_window_then_falls_when_it_closes():
    b = brain(x=500.0, y=100.0, size=(100.0, 100.0))
    b.obstacles = [window(400, 600, 900, 800)]
    run(b, 0.0, 3.0)
    assert b.y == 500.0 and b.support() is not None
    run(b, 3.0, 120.0)
    assert b.y == 500.0 and 400 - 25 <= b.x <= 900 - 75      # 走来走去不掉下去
    b.obstacles = []
    run(b, 123.0, 3.0)
    assert b.y == AREA.bottom


def test_a_throw_bounces_off_the_side_of_a_window():
    b = brain(x=100.0, y=500.0, wander=False, gravity=False, size=(100.0, 100.0), inertia=1.0)
    b.obstacles = [window(600, 300, 900, 900)]
    thrown(b, 25.0, 0.0)
    now = 0.2
    for _ in range(30):
        now += 0.016
        b.tick(now, 0.016, AREA)
        assert b.x <= 500.0
    assert b.vx < 0


def test_a_window_hidden_behind_another_does_not_block():
    b = brain(x=500.0, y=100.0, wander=False, size=(100.0, 100.0))
    # 上面那扇把下面那扇的顶边整个盖住了
    b.obstacles = [window(300, 300, 1000, 950, key=1), window(400, 600, 900, 800, key=2)]
    b.x, b.y = 500.0, 320.0                      # 已经在上面那扇的范围里
    run(b, 0.0, 3.0)
    assert b.y == AREA.bottom


def test_wraps_through_the_screen_before_landing():
    b = brain(x=500.0, y=400.0, wander=False, wraps=3, size=(100.0, 100.0))
    b.obstacles = [window(400, 700, 900, 800)]
    b.drag_start(0.0)
    b.drag_end(0.1, still=True)
    jumps, last, now = 0, b.y, 0.1
    for _ in range(600):
        now += 0.016
        b.tick(now, 0.016, AREA)
        jumps += b.y < last - 500
        last = b.y
    assert jumps == 3 and b.y == 600.0          # 穿完三次才落到窗口上


def test_free_fall_from_the_floor_without_wraps_hops_instead_of_vanishing():
    b = brain(x=500.0, y=AREA.bottom, wander=False, size=(100.0, 100.0))
    b.free_fall(0.0, AREA)
    assert b.y == AREA.bottom and b.vy < 0          # 原地蹦起来，不是瞬移到屏幕外
    now, top = 0.0, b.y
    for _ in range(200):
        now += 0.02
        b.tick(now, 0.02, AREA)
        top = min(top, b.y)
    assert AREA.top <= top < AREA.bottom             # 一直在屏幕里
    assert b.y == AREA.bottom and not b.moving


def test_free_fall_from_the_floor_with_wraps_starts_from_below():
    b = brain(x=500.0, y=AREA.bottom, wander=False, wraps=2, size=(100.0, 100.0))
    b.free_fall(0.0, AREA)
    jumps, last, now = 0, b.y, 0.0
    for _ in range(600):
        now += 0.016
        b.tick(now, 0.016, AREA)
        jumps += b.y < last - 500
        last = b.y
    assert jumps == 2 and b.y == AREA.bottom


@pytest.mark.parametrize("gravity", [True, False])
def test_a_plain_drag_and_throw_also_wraps(gravity):
    """普通拖拽松手也算穿越，不只是点「自由落体」。"""
    b = brain(x=500.0, y=300.0, wander=False, gravity=gravity, wraps=2,
              size=(100.0, 100.0))
    b.drag_start(0.0)
    for k in range(10):                              # 往下甩
        b.drag_to(500.0, 300.0 + 40 * k, 0.016)
    b.drag_end(0.2, still=False)
    jumps, last, now = 0, b.y, 0.2
    for _ in range(900):
        now += 0.016
        b.tick(now, 0.016, AREA)
        jumps += b.y < last - 500
        last = b.y
    assert jumps >= 1


def test_free_fall_drops_through_the_window_it_stands_on():
    b = brain(x=500.0, y=500.0, wander=False, size=(100.0, 100.0))
    b.obstacles = [window(400, 600, 900, 800)]
    b.free_fall(0.0, AREA)
    run(b, 0.0, 4.0)
    assert b.y == AREA.bottom


def test_free_fall_works_without_gravity_then_stays_floating():
    b = brain(x=500.0, y=200.0, wander=False, gravity=False)
    b.free_fall(0.0, AREA)
    run(b, 0.0, 4.0)
    assert b.y == AREA.bottom and not b.moving


def test_window_rects_are_converted_from_physical_pixels():
    from lcsay.ui.pet.winrects import to_logical

    assert to_logical((1920, 0, 3420, 750), 1920, 0, 1.5) == (1920.0, 0.0, 2920.0, 500.0)
    assert to_logical((-300, 150, 0, 300), -1280, 0, 1.0) == (-300.0, 150.0, 0.0, 300.0)


def test_try_button_looks_like_the_vrchat_bubble(qtbot, tmp_path, monkeypatch):
    from lcsay.ui.pages import PAGES, page_index
    from lcsay.ui.pages.pet import PetPage

    ctx, pet = controller(qtbot, tmp_path, monkeypatch, pet_enabled=True)
    ctx.pet = pet
    ctx.engine = SimpleNamespace(preview_messages=lambda pairs: [f"{d} ({o})" for d, o in pairs])
    page = PetPage(ctx, PAGES[page_index("pet")])
    qtbot.addWidget(page)
    pet.sync()
    try:
        page._try()
        assert pet.bubble.sub == ""                      # 没有小字那一行
        assert pet.bubble.text.endswith(")") and " (" in pet.bubble.text   # 原句在括号里
    finally:
        pet.close()

