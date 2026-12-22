"""VR 快捷键卡片：三维视图的手柄拖动、清单与设置写回。"""

from __future__ import annotations

import pytest
import shiboken6
from PySide6.QtCore import QPointF

from lcsay.i18n import current_language, set_language
from lcsay.settings import Settings
from lcsay.ui.context import AppContext
from lcsay.ui.controllers import ensure_controllers, ensure_vr
from lcsay.ui.main_window import MainWindow
from lcsay.ui.pages import page_index
from lcsay.ui.widgets.zone_view import MOVE, ROTATE, SCALE, add
from lcsay.vr import shortcuts
from lcsay.vr.shortcuts import Shortcut


@pytest.fixture
def ctx(qtbot, tmp_path, monkeypatch):
    monkeypatch.setenv("LCSAY_HOME", str(tmp_path))
    previous = current_language()
    set_language("zh")
    context = AppContext(Settings(theme="dark", ui_lang="zh", vr_ocr_enabled=True))
    ensure_controllers(context)
    vr = ensure_vr(context)
    yield context
    vr.close()
    set_language(previous)


@pytest.fixture
def card(qtbot, ctx):
    window = MainWindow(ctx)
    qtbot.addWidget(window)
    window.resize(1200, 900)
    window.show_page(page_index("vr"))
    editor = window.current_page.shortcuts.open_editor()
    editor.view.resize(700, 460)
    yield editor
    if shiboken6.isValid(editor):
        editor.close()
    window.allow_close()
    window.close()


def _drag_axis(view, item, axis, pixels=40.0):
    """顺着某根轴在屏幕上的方向拖 `pixels` 像素。"""
    center = view.project(item.pos)
    tip = view.project(add(item.pos, view.axes(item)[axis]))
    dx, dy = tip.x() - center.x(), tip.y() - center.y()
    length = (dx * dx + dy * dy) ** 0.5
    end = QPointF(center.x() + dx / length * pixels, center.y() + dy / length * pixels)
    return view.dragged(item, axis, center, end)


@pytest.mark.parametrize("axis", [0, 1, 2])
def test_dragging_an_arrow_moves_only_that_axis(card, axis):
    item = Shortcut("a", pos=(0.0, 0.0, 0.0))
    card.view.set_tool(MOVE)
    moved = _drag_axis(card.view, item, axis)
    assert moved.pos[axis] > 0.02
    assert [v for i, v in enumerate(moved.pos) if i != axis] == [0.0, 0.0]


@pytest.mark.parametrize("axis", [0, 1, 2])
def test_scale_and_rotate_handles(card, axis):
    item = Shortcut("a", pos=(0.0, 0.0, 0.0), size=(0.2, 0.2, 0.2))
    card.view.set_tool(SCALE)
    assert _drag_axis(card.view, item, axis).size[axis] > 0.22
    card.view.set_tool(ROTATE)
    center = card.view.project(item.pos)
    turned = card.view.dragged(item, axis, center + QPointF(60, 0), center + QPointF(0, -60))
    assert abs(turned.rot[axis]) == pytest.approx(90.0, abs=0.01)


def test_handles_can_be_picked_and_dragging_saves(card):
    view = card.view
    card.select("talk")
    item = card.current()
    center = view.project(item.pos)
    tip = view.project(add(item.pos, (0.0, view._meters(78, item.pos), 0.0)))
    assert view.handle_at(center) == 3 and view.handle_at(tip) == 1
    card._dragged(view.dragged(item, 1, tip, tip - QPointF(0, 30)))
    card._commit()
    assert card.current().pos[1] > item.pos[1]
    assert card.ctx.settings.vr_shortcuts is None         # 还没点保存
    ctx_settings = card.ctx.settings
    card.save()
    assert ctx_settings.vr_shortcuts is not None


def test_list_inspector_and_reset(card):
    assert card.ctx.settings.vr_shortcuts is None and len(card.row_widgets) == 3
    card.add()
    assert len(card.items) == 5 and card.current().action == "speaker"
    card._change(gesture="long", button="grip")
    assert card.current().hold_s == shortcuts.TIMED["long"] and not card.hold.isHidden()
    card._change(gesture="hold")                       # 「按住生效」只给说话用
    assert card.current().gesture == "press"
    card._change(action="window", gesture="pull")
    assert card.current().gesture == "pull" and card.where.isHidden()
    key = card.selected
    card.toggle(key, False)
    assert not next(s for s in card.items if s.id == key).enabled
    assert card.current().enabled                        # 停用组收着：改选别的
    card.remove(key)
    assert len(card.items) == 4
    card.reset()
    assert card.ctx.settings.vr_shortcuts is None


def test_order_is_priority_and_disabled_ones_are_grouped(card):
    first, second = [s.id for s in card.items][:2]
    card.move_to(second, 0)
    assert [s.id for s in card.items][:2] == [second, first]
    assert card.row_widgets[second].number == 1 and card.selected == second
    off = next(s.id for s in card.items if not s.enabled)
    assert off not in card.row_widgets                   # 停用的收在折叠组里
    card.off_toggle.click()
    assert card.row_widgets[off].number is None
    card.row_widgets[second].eye.click()                 # 眼睛就是开关
    assert not card.items[0].enabled and card.row_widgets[first].number == 1


def test_cancel_discards_and_folding_deselects_disabled(card, ctx):
    summary = card.owner.current_page.shortcuts
    card.off_toggle.click()
    card.select("top")
    assert card.current().id == "top"
    card.off_toggle.click()                              # 收起：停用的那条不再选着
    assert card.current().enabled and "top" not in card.row_widgets
    card.remove("talk")
    card.cancel_button.click()
    assert ctx.settings.vr_shortcuts is None and summary.editor is None
    assert len(summary.lines) == 3


def test_view_gizmo_switches_views(card):
    view = card.view
    seen = set()
    for _depth, at, name, _axis, _positive in view.cone_points():
        view.set_view("free")
        if view.view_at(at) == name:
            view.set_view(name)
            seen.add(view.view_name)
    assert {"right", "left", "top", "front", "back"} <= seen
    middle = view._compass_center()
    assert view.view_at(middle) == "projection"
    near = view.project((0.0, 0.0, 0.3)).x() - view.project((0.1, 0.0, 0.3)).x()
    view.toggle_projection()
    far = view.project((0.0, 0.0, -0.3)).x() - view.project((0.1, 0.0, -0.3)).x()
    flat = view.project((0.0, 0.0, 0.3)).x() - view.project((0.1, 0.0, 0.3)).x()
    assert view.ortho and abs(flat) != pytest.approx(abs(near))
    assert abs(far) == pytest.approx(abs(flat))          # 正交：远近一样大
    view.tool_buttons[ROTATE].click()
    assert view.tool == ROTATE


def test_same_spot_same_gesture_is_flagged(card):
    card.add()
    card._change(action="clear", anchor="head", pos=(0.09, -0.03, -0.09))
    assert not card.warning.isHidden()
    card._change(button="b")
    assert card.warning.isHidden()


def test_view_paints(card):
    image = card.view.grab().toImage()
    assert not image.isNull()
    card.select("talk")
    card._change(shape="capsule", gesture="swipe")
    assert not card.reach.isHidden() and not card.combos["direction"].isHidden()
    for tool in (ROTATE, SCALE, MOVE):
        card.view.set_tool(tool)
        card.view.hands = {"left": (-0.2, 0.0, 0.2), "right": (0.2, 0.0, 0.2)}
        card.view.grab()


def test_page_card_summarises_and_follows_the_editor(card, ctx):
    summary = card.owner.current_page.shortcuts
    assert summary.editor is card and len(summary.lines) == 3     # 过顶那条默认停用
    card.toggle("talk", False)
    assert len(summary.lines) == 3                       # 保存前摘要不动
    card.save()
    assert summary.editor is None and len(summary.lines) == 2
