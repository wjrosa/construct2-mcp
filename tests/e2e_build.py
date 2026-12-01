"""End-to-end: build a small game from a Construct 2 template with the file tools.

Usage: python tests/e2e_build.py OUT_DIR
Creates OUT_DIR/<project>.caproj from the StandardLandscape16-9 template, then
adds objects, behaviors, variables, instances, a layer, a group and events.
Open the result in Construct 2 to check it loads (tests/e2e_editor.py does that).
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from construct2_mcp import ops  # noqa: E402
from construct2_mcp.catalog import install_dir  # noqa: E402
from construct2_mcp.events import build_item, insert_items, render  # noqa: E402
from construct2_mcp.project import Project, capx_extract  # noqa: E402

out = Path(sys.argv[1])
cap = capx_extract(install_dir() / "templates" / "StandardLandscape16-9.capx", out)
pr = Project(cap)
ops.set_project_settings(pr, {"name": "MCP E2E", "version": "1.0.0.0"})
print(ops.create_object(pr, "Hero", "Sprite"))
print(ops.add_behavior(pr, "Hero", "8Direction"))
print(ops.add_instance_variable(pr, "Hero", "hp", "number", 3))
print(ops.create_object(pr, "Label", "Text"))
print(ops.create_object(pr, "Keyboard", "Keyboard"))
lay = next(iter(pr.layouts()))
print(ops.add_layer(pr, lay, "HUD"))
print(ops.add_instance(pr, lay, "Hero", 400, 300, variables={"hp": 5}, behaviors={"8Direction": {"max-speed": 300}}))
print(ops.add_instance(pr, lay, "Label", 20, 20, layer="HUD", width=400, properties={"text": "hello"}))
sheet_name = pr.layout(lay).root.findtext("event-sheet")
sheet = pr.sheet(sheet_name)
items = [
    {"type": "variable", "name": "Score", "var_type": "number", "value": 0},
    {"type": "comment", "text": "Built by construct2-mcp"},
    {"conditions": [{"object": "System", "ace": "Every tick"}],
     "actions": [{"object": "Label", "ace": "Set text", "params": ['"HP: " & Hero.hp & "  Score: " & Score']}]},
    {"type": "group", "title": "Controls", "events": [
        {"conditions": [{"object": "Keyboard", "ace": "On key pressed", "params": ["Space"]}],
         "actions": [{"object": "System", "ace": "Add to", "params": {"Variable": "Score", "Value": 1}},
                     {"object": "Hero", "ace": "Subtract from", "params": ["hp", 1]}],
         "sub_events": [
             {"conditions": [{"object": "Hero", "ace": "Compare instance variable", "params": ["hp", "<=", 0]}],
              "actions": [{"object": "Hero", "ace": "Destroy"}]},
             {"conditions": [{"object": "System", "ace": "Else"}],
              "actions": [{"object": "Hero", "behavior": "8Direction", "ace": "Set max speed",
                           "params": ["Self.8Direction.MaxSpeed + 20"]}]}]}]},
    {"conditions": [{"object": "Hero", "ace": "Is outside layout"},
                    {"object": "Hero", "ace": "Is visible", "inverted": True}], "or": True,
     "actions": [{"object": "System", "ace": "Restart layout"}]},
]
insert_items(sheet, [build_item(pr, it) for it in items])
pr.touch(sheet)
print("written:", pr.save())
pr2 = Project(cap)
print(render(pr2, pr2.sheet(sheet_name).root))
print(json.dumps(ops.list_instances(pr2, lay), indent=1))
print(cap)
