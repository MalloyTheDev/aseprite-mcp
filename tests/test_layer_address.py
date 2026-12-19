"""Layer addresses (issue 305): `#2`, `#3/1`, against a real Aseprite.

A layer's name need not be unique: duplicating a layer, or two groups each holding a
"body", gives two layers one name. `find_layer` used to take the first it met, so a write
could land on a layer other than the one meant. A layer can now also be named by its
address, the stack path from the sprite down through its groups (each step a stackIndex,
1-based from the bottom, as `get_sprite_info` reports it), and a name several layers share
is refused with the address of each. A name only one layer has behaves exactly as before.

The checks read raw pixels back from each layer on its own (`get_pixels(layer=...)`), so a
write that reached the wrong layer cannot pass by looking right in the composite.
"""

from __future__ import annotations

import pytest

from aseprite_mcp.core.errors import AsepriteMCPError, LuaToolError
from aseprite_mcp.core.runner import run_lua
from aseprite_mcp.tools import batch, cels, drawing, effects, export, frames, inspect, layers, sprite

RED = "#ff0000"
BLUE = "#0000ff"
EMPTY = "#00000000"


def canvas(request, width: int = 8, height: int = 8) -> str:
    name = f"address/{request.node.name}.aseprite"
    sprite.create_sprite(name, width, height, overwrite=True)
    return name


def pixel(name: str, layer: str, x: int = 1, y: int = 1) -> str:
    return inspect.get_pixels(name, x, y, 1, 1, layer=layer)["pixels"][0][0].lower()


def addresses(layers_info: list[dict]) -> list[tuple[str, str]]:
    out = []
    for lyr in layers_info:
        out.append((lyr["address"], lyr["name"]))
        out += addresses(lyr.get("layers") or [])
    return out


def two_bodies(request) -> str:
    """`Layer 1` renamed `body` at #1, and a second `body` at #2."""
    name = canvas(request)
    layers.rename_layer(name, "Layer 1", "body")
    layers.add_layer(name, "body")
    assert addresses(inspect.get_sprite_info(name)["layers"]) == [("#1", "body"), ("#2", "body")]
    return name


def test_an_address_reaches_the_second_of_two_layers_with_one_name(request):
    name = two_bodies(request)
    drawing.draw_pixels(name, [{"x": 1, "y": 1}], color=RED, layer="#2")
    assert pixel(name, "#2") == "#ff0000ff"
    assert pixel(name, "#1") == EMPTY                      # the first is untouched


def test_a_name_two_layers_share_is_refused_with_the_address_of_each(request):
    name = two_bodies(request)
    with pytest.raises(LuaToolError) as refused:
        drawing.draw_pixels(name, [{"x": 1, "y": 1}], color=RED, layer="body")
    assert "2 layers are named 'body'. Pass one of these as layer instead: '#1', '#2'." \
        in str(refused.value)
    assert pixel(name, "#1") == EMPTY and pixel(name, "#2") == EMPTY


def test_a_layer_inside_a_group_is_reached_by_its_path(request):
    name = two_bodies(request)
    layers.add_group_layer(name, "grp")
    layers.add_layer(name, "body", group="grp")
    info = inspect.get_sprite_info(name)["layers"]
    assert addresses(info) == [("#1", "body"), ("#2", "body"), ("#3", "grp"), ("#3/1", "body")]
    with pytest.raises(LuaToolError, match=r"3 layers are named 'body'\. Pass one of these as "
                       r"layer instead: '#1', '#2', '#3/1' \(inside group 'grp'\)\."):
        drawing.draw_pixels(name, [{"x": 1, "y": 1}], color=RED, layer="body")
    drawing.draw_pixels(name, [{"x": 2, "y": 2}], color=BLUE, layer="#3/1")
    assert pixel(name, "#3/1", 2, 2) == "#0000ffff"
    assert pixel(name, "#1", 2, 2) == EMPTY and pixel(name, "#2", 2, 2) == EMPTY


def test_an_address_that_leads_nowhere_says_why(request):
    name = two_bodies(request)
    layers.add_group_layer(name, "grp")
    for address, why in (
            ("#9", r"the sprite has 3 layer\(s\), numbered from 1 at the bottom, and no layer 9"),
            ("#3/1", r"the group at '#3' has 0 layer\(s\)"),
            ("#1/1", r"'#1' is the layer 'body', not a group")):
        with pytest.raises(LuaToolError, match=r"Layer address '" + address + "' leads nowhere: " + why):
            drawing.draw_pixels(name, [{"x": 1, "y": 1}], color=RED, layer=address)


def test_a_string_that_is_not_an_address_and_no_name_is_still_no_layer_named(request):
    name = two_bodies(request)
    for missing in ("ghost", "#", "#a", "#1/", "#1//2", "# 1", "2", "12", "x2/1",
                    "#0", "#02", "#1/01"):
        with pytest.raises(LuaToolError, match=r"No layer named '" + missing.replace("#", "#") + "'"):
            drawing.draw_pixels(name, [{"x": 1, "y": 1}], color=RED, layer=missing)


def test_a_layer_literally_named_like_an_address(request):
    """A layer named `#1` in second position: its name points at it and the address `#1`
    at another layer, so the string is refused as ambiguous, and `#2` reaches it."""
    name = canvas(request)
    layers.add_layer(name, "#1")
    with pytest.raises(LuaToolError, match=r"Layer '#1' is ambiguous: it is the name of the "
                       r"layer at '#2' and the address of the layer 'Layer 1'\. Pass '#2'"):
        drawing.draw_pixels(name, [{"x": 1, "y": 1}], color=RED, layer="#1")
    drawing.draw_pixels(name, [{"x": 1, "y": 1}], color=RED, layer="#2")
    # "#1" itself is still ambiguous here, so the bottom layer is read by its own name.
    assert pixel(name, "#2") == "#ff0000ff" and pixel(name, "Layer 1") == EMPTY
    # A layer whose name is its own address is that layer either way: no ambiguity.
    layers.rename_layer(name, "#2", "#2")
    drawing.draw_pixels(name, [{"x": 2, "y": 2}], color=BLUE, layer="#2")
    assert pixel(name, "#2", 2, 2) == "#0000ffff" and pixel(name, "#1", 2, 2) == EMPTY


def test_a_name_only_one_layer_has_resolves_as_before(request):
    name = two_bodies(request)
    layers.add_layer(name, "ink")
    drawing.draw_pixels(name, [{"x": 1, "y": 1}], color=RED, layer="ink")
    assert pixel(name, "#3") == "#ff0000ff" and pixel(name, "ink") == "#ff0000ff"
    assert pixel(name, "#1") == EMPTY and pixel(name, "#2") == EMPTY


def test_no_layer_and_a_number_resolve_as_before(request):
    name = two_bodies(request)
    layers.add_layer(name, "ink")
    got = run_lua("""
    local spr = open_sprite(ARG.src)
    RESULT = { top = find_layer(spr, nil).name, second = find_layer(spr, 2).stackIndex,
               third = find_layer(spr, 3.0).name }
    local ok, err = pcall(function() return find_layer(spr, 4) end)
    RESULT.four = tostring(err)
    """, {"src": inspect.get_sprite_info(name)["filename"]})
    assert got["top"] == "ink" and got["second"] == 2 and got["third"] == "ink"
    assert "No layer at index 4" in got["four"]


def test_the_layer_info_carries_each_address(request):
    name = two_bodies(request)
    layers.add_group_layer(name, "grp")
    layers.add_layer(name, "a", group="grp")
    layers.add_layer(name, "b", group="grp")
    info = inspect.get_sprite_info(name)["layers"]
    assert addresses(info) == [("#1", "body"), ("#2", "body"), ("#3", "grp"), ("#3/1", "a"),
                               ("#3/2", "b")]
    for address, _ in addresses(info):
        assert inspect.get_pixels(name, 0, 0, 1, 1, layer=address)["pixels"] if address != "#3" \
            else True


def test_apply_operations_goes_through_the_same_resolver(request):
    name = two_bodies(request)
    batch.apply_operations(name, [{"op": "set_pixel", "args": {"x": 1, "y": 1, "color": RED,
                                                               "layer": "#2"}}])
    assert pixel(name, "#2") == "#ff0000ff" and pixel(name, "#1") == EMPTY
    with pytest.raises(AsepriteMCPError, match=r"2 layers are named 'body'"):
        batch.apply_operations(name, [{"op": "set_pixel", "args": {"x": 2, "y": 2, "color": RED,
                                                                   "layer": "body"}}])


def test_cast_shadow_between_two_layers_with_one_name(request):
    """Subject and ground both named `body`: the old name comparison refused this as the
    subject being its own ground. They are two layers, and identity says so."""
    name = canvas(request, 16, 16)
    layers.rename_layer(name, "Layer 1", "body")
    drawing.draw_rectangle(name, 0, 12, 16, 4, RED, filled=True, layer="body")       # the floor
    layers.add_layer(name, "body")
    drawing.draw_rectangle(name, 6, 4, 4, 8, BLUE, filled=True, layer="#2")          # the subject
    ramp = ["#202020", "#404040"]
    done = effects.cast_shadow(name, "#2", ramp, ground_layer="#1")
    assert done["ground_layer"] == "body"
    # The shadow layer went in beside the subject; the subject is the top `body` now.
    stack = addresses(inspect.get_sprite_info(name)["layers"])
    top_body = [address for address, called in stack if called == "body"][-1]
    assert top_body != "#1"
    layers.rename_layer(name, top_body, "hero")
    # The same layer named by two routes, its name and its address, is still refused.
    with pytest.raises(AsepriteMCPError, match=r"ground_layer resolves to the subject layer"):
        effects.cast_shadow(name, "hero", ramp, ground_layer=top_body, new_layer="shadow2")


def test_an_effect_layer_name_two_layers_share_is_refused(request):
    name = canvas(request, 16, 16)
    drawing.draw_rectangle(name, 0, 12, 16, 4, RED, filled=True)
    layers.add_layer(name, "glow")
    layers.add_layer(name, "glow")
    layers.add_layer(name, "subject")
    drawing.draw_rectangle(name, 6, 4, 4, 8, BLUE, filled=True, layer="subject")
    with pytest.raises(AsepriteMCPError, match=r"2 layers are already named 'glow' \(at '#2', "
                       r"'#3'\)"):
        effects.cast_shadow(name, "subject", ["#202020", "#404040"], ground_y=12, new_layer="glow")


def test_an_export_of_a_name_two_layers_share_is_refused(request, tmp_path):
    name = two_bodies(request)
    with pytest.raises(AsepriteMCPError, match=r"2 layers are named 'body', and this export "
                       r"selects a layer by name only"):
        export.export_layer(name, "body", "address/body.png", overwrite=True)
    with pytest.raises(AsepriteMCPError, match=r"Layer addresses such as '#2' are not supported"):
        export.export_layer(name, "#2", "address/body.png", overwrite=True)
    layers.rename_layer(name, "#2", "top")
    assert export.export_layer(name, "top", "address/top.png", overwrite=True)


def test_an_effect_layer_in_another_group_is_not_below_the_subject(request):
    """The effect layer `fx` is first at the top level, at #1. A subject second in a group
    has the stack index one above it, and is still not the layer `fx` sits below."""
    name = canvas(request, 16, 16)
    drawing.draw_rectangle(name, 6, 4, 4, 8, BLUE, filled=True)
    ramp = ["#202020", "#404040"]
    effects.cast_shadow(name, "Layer 1", ramp, ground_y=12, new_layer="fx")
    layers.add_group_layer(name, "grp")
    layers.add_layer(name, "pad", group="grp")
    layers.add_layer(name, "hero", group="grp")
    stack = addresses(inspect.get_sprite_info(name)["layers"])
    assert ("#1", "fx") in stack and ("#3/2", "hero") in stack
    drawing.draw_rectangle(name, 6, 4, 4, 8, BLUE, filled=True, layer="hero")
    # Both addresses are named, and the way forward is one that exists: move_layer cannot
    # move a layer into a group, so it is not offered (#331).
    with pytest.raises(AsepriteMCPError, match=r"The layer named 'fx' \(at '#1'\) is not "
                       r"directly below 'hero' \(at '#3/2'\).*It is in a different group from "
                       r"'hero', and move_layer only reorders within a group, so pass new_layer "
                       r"with a different name, or remove_layer '#1'"):
        effects.cast_shadow(name, "hero", ramp, ground_y=12, new_layer="fx")


def test_a_leading_zero_is_not_an_address_so_the_string_is_only_a_name(request):
    """`#02` names the layer called `#02`, even with a layer at #2 (L4): one place has
    one spelling, so no string is both a name and a second spelling of an address."""
    name = canvas(request)
    layers.add_layer(name, "#02")
    drawing.draw_pixels(name, [{"x": 1, "y": 1}], color=RED, layer="#02")
    assert pixel(name, "#2") == "#ff0000ff" and pixel(name, "#1") == EMPTY


def three_layers(request) -> str:
    """`a` at #1, `b` at #2, `c` at #3."""
    name = canvas(request)
    layers.rename_layer(name, "Layer 1", "a")
    layers.add_layer(name, "b")
    layers.add_layer(name, "c")
    return name


def test_an_address_after_the_stack_changed_in_the_batch_is_refused_and_nothing_is_drawn(request):
    """The measured case: `#2` written for `b`, after `#1` is removed, led to `c`."""
    name = three_layers(request)
    ops = [{"op": "remove_layer", "args": {"layer": "#1"}},
           {"op": "set_pixel", "args": {"x": 1, "y": 1, "color": RED, "layer": "#2"}}]
    for dry_run in (True, False):
        with pytest.raises(AsepriteMCPError, match=r"op 1 \(set_pixel\): layer '#2' is a layer "
                           r"address, and op 0 \(remove_layer\) changed the layer stack earlier "
                           r"in this batch.*split the batch after op 0\. Nothing was applied\."):
            batch.apply_operations(name, ops, dry_run=dry_run)
    assert addresses(inspect.get_sprite_info(name)["layers"]) == [("#1", "a"), ("#2", "b"),
                                                                    ("#3", "c")]
    assert pixel(name, "b") == EMPTY and pixel(name, "c") == EMPTY
    # An added layer changes the stack too, and `to_layer` and `group` are layer args.
    for op in ({"op": "copy_cel", "args": {"layer": "a", "from": 1, "to": 1, "to_layer": "#3"}},
               {"op": "add_layer", "args": {"name": "x", "group": "#1"}}):
        with pytest.raises(AsepriteMCPError, match=r"op 1 .* changed the layer stack"):
            batch.apply_operations(name, [{"op": "add_layer", "args": {"name": "n"}}, op],
                                   dry_run=True)


def test_an_address_before_the_stack_changes_and_names_after_it_work(request):
    name = three_layers(request)
    batch.apply_operations(name, [
        {"op": "set_pixel", "args": {"x": 1, "y": 1, "color": RED, "layer": "#2"}},
        {"op": "remove_layer", "args": {"layer": "#1"}},
        {"op": "set_pixel", "args": {"x": 2, "y": 2, "color": BLUE, "layer": "c"}},
        {"op": "set_pixel", "args": {"x": 3, "y": 3, "color": BLUE}},
    ])
    assert addresses(inspect.get_sprite_info(name)["layers"]) == [("#1", "b"), ("#2", "c")]
    assert pixel(name, "b") == "#ff0000ff" and pixel(name, "c") == EMPTY
    assert pixel(name, "c", 2, 2) == "#0000ffff" and pixel(name, "c", 3, 3) == "#0000ffff"
    assert pixel(name, "b", 2, 2) == EMPTY


def test_add_layer_finds_its_group_before_it_makes_the_layer(request):
    """L3: the group used to be found after the new layer was made, so an address saw
    one layer more than the caller had: `#4` in a stack of 3 said "4 layer(s)"."""
    name = three_layers(request)
    layers.add_group_layer(name, "grp")                       # #4
    for add in (lambda: layers.add_layer(name, "x", group="#5"),
                lambda: batch.apply_operations(name, [{"op": "add_layer",
                                                       "args": {"name": "x", "group": "#5"}}])):
        with pytest.raises(AsepriteMCPError, match=r"the sprite has 4 layer\(s\).* no layer 5"):
            add()
    layers.add_layer(name, "in", group="#4")
    batch.apply_operations(name, [{"op": "add_layer", "args": {"name": "too", "group": "#4"}}])
    assert addresses(inspect.get_sprite_info(name)["layers"]) == [
        ("#1", "a"), ("#2", "b"), ("#3", "c"), ("#4", "grp"), ("#4/1", "in"), ("#4/2", "too")]


# ----- issue 331: an effect for a layer inside a group stays inside that group ----------

RAMP = ["#202020", "#404040"]


def stack_of(name: str) -> list[tuple[str, str]]:
    return addresses(inspect.get_sprite_info(name)["layers"])


def grouped_hero(request) -> str:
    """The issue's reproduction: `Layer 1` at #1, `grp` at #2 holding only `hero`."""
    name = canvas(request, 16, 16)
    layers.add_group_layer(name, "grp")
    layers.add_layer(name, "hero", group="grp")
    drawing.draw_rectangle(name, 6, 4, 4, 8, BLUE, filled=True, layer="hero")
    assert stack_of(name) == [("#1", "Layer 1"), ("#2", "grp"), ("#2/1", "hero")]
    return name


def second_frame(name: str, subject: str = "hero") -> None:
    """Frame 2 with the subject drawn again and the effect layer empty there. A copy of
    frame 1 would carry the effect's cel along, which is a different refusal."""
    frames.add_frame(name)
    drawing.draw_rectangle(name, 6, 4, 4, 8, BLUE, filled=True, layer=subject, frame=2)


def written(name: str, layer: str, frame: int = 1) -> int:
    """Solid pixels on one layer alone, so a write to the wrong layer cannot hide."""
    px = inspect.get_pixels(name, 0, 0, 16, 16, layer=layer, frame=frame)["pixels"]
    return sum(1 for row in px for p in row if not p.lower().endswith("00"))


@pytest.mark.parametrize("effect", ["cast_shadow", "glow"])
def test_an_effect_for_a_grouped_subject_goes_inside_the_group_and_is_reused(request, effect):
    name = grouped_hero(request)

    def apply(frame: int) -> dict:
        if effect == "cast_shadow":
            return effects.cast_shadow(name, "hero", RAMP, ground_y=12, new_layer="fx",
                                       frame=frame)
        return effects.glow(name, RAMP, radius=1, layer="hero", new_layer="fx", frame=frame)

    apply(1)
    after = [("#1", "Layer 1"), ("#2", "grp"), ("#2/1", "fx"), ("#2/2", "hero")]
    assert stack_of(name) == after
    assert written(name, "#2/1") > 0
    hero_pixels = written(name, "hero")
    second_frame(name)
    apply(2)                                           # reused, not refused
    assert stack_of(name) == after                     # no second layer anywhere
    assert written(name, "#2/1", frame=2) > 0
    assert cels.get_cel(name, "#2/1", 1)["exists"] and cels.get_cel(name, "#2/1", 2)["exists"]
    assert written(name, "hero") == hero_pixels         # the subject itself is untouched


def test_add_drop_shadow_for_a_grouped_layer_goes_inside_the_group(request):
    name = grouped_hero(request)
    effects.add_drop_shadow(name, "hero")
    assert stack_of(name) == [("#1", "Layer 1"), ("#2", "grp"), ("#2/1", "hero shadow"),
                              ("#2/2", "hero")]
    assert written(name, "#2/1") > 0


def test_add_drop_shadow_for_a_top_level_layer_is_unchanged(request):
    name = canvas(request, 16, 16)
    layers.add_layer(name, "hero")
    drawing.draw_rectangle(name, 6, 4, 4, 8, BLUE, filled=True, layer="hero")
    effects.add_drop_shadow(name, "hero")
    assert stack_of(name) == [("#1", "Layer 1"), ("#2", "hero shadow"), ("#3", "hero")]


def test_an_effect_in_a_group_two_deep_lands_directly_below_a_middle_subject(request):
    """`hero` sits between two siblings in `inner`, itself inside `outer`, so the effect
    has a layer to land above and one to land below; both stay where they were."""
    # No tool nests a group in a group, so the stack is built directly.
    name = canvas(request, 16, 16)
    layers.add_group_layer(name, "outer")
    layers.add_layer(name, "floor", group="outer")
    run_lua("""
    local spr = open_sprite(ARG.src)
    local outer = find_layer(spr, "outer")
    local inner = spr:newGroup(); inner.name = "inner"; inner.parent = outer
    for _, n in ipairs({"under", "hero", "over"}) do
      local l = spr:newLayer(); l.name = n; l.parent = inner
    end
    save_sprite(spr)
    RESULT = {}
    """, {"src": inspect.get_sprite_info(name)["filename"]})
    assert stack_of(name) == [("#1", "Layer 1"), ("#2", "outer"), ("#2/1", "floor"),
                              ("#2/2", "inner"), ("#2/2/1", "under"), ("#2/2/2", "hero"),
                              ("#2/2/3", "over")]
    drawing.draw_rectangle(name, 6, 4, 4, 8, BLUE, filled=True, layer="hero")
    effects.cast_shadow(name, "#2/2/2", RAMP, ground_y=12, new_layer="fx")
    assert stack_of(name) == [("#1", "Layer 1"), ("#2", "outer"), ("#2/1", "floor"),
                              ("#2/2", "inner"), ("#2/2/1", "under"), ("#2/2/2", "fx"),
                              ("#2/2/3", "hero"), ("#2/2/4", "over")]
    assert written(name, "#2/2/2") > 0
    second_frame(name)
    effects.cast_shadow(name, "hero", RAMP, ground_y=12, new_layer="fx", frame=2)
    assert written(name, "#2/2/2", frame=2) > 0
    assert len(stack_of(name)) == 8


def test_an_effect_for_the_lowest_of_several_grouped_layers(request):
    """A subject first in its group, with a sibling above it."""
    name = grouped_hero(request)
    layers.add_layer(name, "cape", group="grp")
    effects.glow(name, RAMP, radius=1, layer="hero", new_layer="fx")
    assert stack_of(name) == [("#1", "Layer 1"), ("#2", "grp"), ("#2/1", "fx"),
                              ("#2/2", "hero"), ("#2/3", "cape")]


def test_an_effect_in_a_hidden_group_is_hidden_with_it(request):
    """The point of the fix: inside the group, the group's visibility governs the effect
    as it governs the subject. Outside it, a hidden hero kept a visible shadow. The
    group's own setting is not changed by the call. (Group opacity is not tested: this
    Aseprite reads a group's opacity as nil and ignores a write to it.)"""
    name = grouped_hero(request)
    layers.set_layer_properties(name, "grp", visible=False)
    effects.cast_shadow(name, "hero", RAMP, ground_y=12, new_layer="fx")
    info = inspect.get_sprite_info(name)["layers"]
    grp = info[1]
    assert (grp["name"], grp["isVisible"]) == ("grp", False)
    assert [(lyr["address"], lyr["name"]) for lyr in grp["layers"]] == [("#2/1", "fx"),
                                                                       ("#2/2", "hero")]
    assert written(name, "#2/1") > 0
    # The composite shows nothing of the group: no shadow pixel leaks out of it.
    flat = inspect.get_pixels(name, 0, 0, 16, 16)["pixels"]
    assert all(p.lower().endswith("00") for row in flat for p in row)


def test_a_misplaced_effect_layer_in_the_same_group_names_the_move_that_fixes_it(request):
    """Refused rather than repaired, and the index given is the one that works."""
    name = grouped_hero(request)
    effects.cast_shadow(name, "hero", RAMP, ground_y=12, new_layer="fx")
    layers.move_layer(name, "fx", 2)                   # now above the subject
    assert stack_of(name)[2:] == [("#2/1", "hero"), ("#2/2", "fx")]
    second_frame(name)
    with pytest.raises(AsepriteMCPError, match=r"The layer named 'fx' \(at '#2/2'\) is not "
                       r"directly below 'hero' \(at '#2/1'\).*move_layer it to index 1, or "
                       r"pass new_layer with a different name\."):
        effects.cast_shadow(name, "hero", RAMP, ground_y=12, new_layer="fx", frame=2)
    assert stack_of(name)[2:] == [("#2/1", "hero"), ("#2/2", "fx")]   # nothing moved
    layers.move_layer(name, "fx", 1)
    effects.cast_shadow(name, "hero", RAMP, ground_y=12, new_layer="fx", frame=2)
    assert stack_of(name)[2:] == [("#2/1", "fx"), ("#2/2", "hero")]


def test_a_misplaced_effect_layer_below_but_not_adjacent_names_its_own_index(request):
    """The other direction: fx two below the subject moves up to sit right under it."""
    name = canvas(request, 16, 16)
    layers.add_layer(name, "hero")
    drawing.draw_rectangle(name, 6, 4, 4, 8, BLUE, filled=True, layer="hero")
    effects.cast_shadow(name, "hero", RAMP, ground_y=12, new_layer="fx")
    layers.move_layer(name, "fx", 1)                   # below Layer 1, two under hero
    assert stack_of(name) == [("#1", "fx"), ("#2", "Layer 1"), ("#3", "hero")]
    second_frame(name)
    with pytest.raises(AsepriteMCPError, match=r"\(at '#1'\) is not directly below 'hero' "
                       r"\(at '#3'\).*move_layer it to index 2,"):
        effects.cast_shadow(name, "hero", RAMP, ground_y=12, new_layer="fx", frame=2)
    layers.move_layer(name, "fx", 2)
    effects.cast_shadow(name, "hero", RAMP, ground_y=12, new_layer="fx", frame=2)
    assert stack_of(name) == [("#1", "Layer 1"), ("#2", "fx"), ("#3", "hero")]
