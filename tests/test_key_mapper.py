from __future__ import annotations

import pytest

from clavicore_bridge.geometry import GeometryTable, default_geometry_path
from clavicore_bridge.key_mapper import KeyMapper
from clavicore_bridge.protocol import KeyEvent


def make_mapper() -> KeyMapper:
    return KeyMapper(GeometryTable.load(default_geometry_path()))


def test_play_key_maps_directly_and_anti_repeats():
    mapper = make_mapper()

    assert mapper.handle_event(0, True) == [KeyEvent(25, True)]
    assert mapper.handle_event(0, True) == []
    assert mapper.handle_event(0, False) == [KeyEvent(25, False)]
    assert mapper.handle_event(0, False) == []


def test_toggle_position_is_not_translated():
    mapper = make_mapper()
    assert mapper.handle_event(11, True) == []
    assert mapper.handle_event(11, False) == []


def test_positions_40_and_45_map_to_66_and_71():
    mapper = make_mapper()
    assert mapper.handle_event(40, True) == [KeyEvent(66, True)]
    assert mapper.handle_event(40, False) == [KeyEvent(66, False)]
    assert mapper.handle_event(45, True) == [KeyEvent(71, True)]
    assert mapper.handle_event(45, False) == [KeyEvent(71, False)]


def test_cli_hold_does_not_cut_itemx_position():
    mapper = make_mapper()
    assert mapper.handle_event(0, True) == [KeyEvent(25, True)]

    assert mapper.hold_positions([25]) == []
    assert mapper.release_positions([25]) == []
    assert mapper.held_positions == (25,)

    assert mapper.handle_event(0, False) == [KeyEvent(25, False)]
    assert mapper.held_positions == ()


def test_cli_hold_refcount_is_idempotent():
    mapper = make_mapper()
    assert mapper.hold_positions([13]) == [KeyEvent(13, True)]
    assert mapper.hold_positions([13]) == []
    assert mapper.release_positions([13]) == []
    assert mapper.held_positions == (13,)
    assert mapper.release_positions([13]) == [KeyEvent(13, False)]
    assert mapper.held_positions == ()


def test_release_all_purges_both_sources():
    mapper = make_mapper()
    mapper.handle_event(0, True)
    mapper.hold_positions([13, 25])
    assert mapper.held_positions == (13, 25)

    events = mapper.release_all()
    assert events == [KeyEvent(13, False), KeyEvent(25, False)]
    assert mapper.held_positions == ()
    assert mapper.held_itemx == {}


def test_hold_rejects_out_of_range_position():
    mapper = make_mapper()
    with pytest.raises(ValueError):
        mapper.hold_positions([85])
    with pytest.raises(ValueError):
        mapper.release_positions([0])
