"""Drive the server over real MCP stdio: create a project, build a tiny game, open it in
Construct 2, export it to HTML5 and close the editor.

Usage: python tests/mcp_e2e.py WORK_DIR [--editor]
Without --editor only the file tools run (no Construct 2 window is opened).
"""
import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters, stdio_client

WORK = Path(sys.argv[1]).resolve()
EDITOR = "--editor" in sys.argv


async def main():
    params = StdioServerParameters(command=sys.executable, args=["-m", "construct2_mcp.server"],
                                   env={"C2MCP_EDITOR_SYNC": "skip", "SYSTEMROOT": "C:\\Windows",
                                        "LOCALAPPDATA": str(WORK / "appdata"), "APPDATA": str(WORK / "appdata"),
                                        "PATH": ""})
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()

            async def call(tool, **args):
                print(f">>> {tool}", flush=True)
                res = await s.call_tool(tool, args)
                text = "".join(getattr(c, "text", "") for c in res.content)
                if res.is_error:
                    raise SystemExit(f"{tool} FAILED: {text}")
                print(f"--- {tool}: {text[:300]}", flush=True)
                return res

            proj = str(WORK / "Dodge")
            await call("project_create", folder=proj, name="Dodge")
            await call("object_create", project=proj, name="Player", plugin="Sprite", x=427, y=400)
            await call("object_add_behavior", project=proj, object="Player", behavior="8 Direction")
            await call("object_add_behavior", project=proj, object="Player", behavior="Bound to layout")
            await call("object_create", project=proj, name="Rock", plugin="Sprite")
            await call("object_add_behavior", project=proj, object="Rock", behavior="Bullet",
                       properties={"Speed": 250})
            await call("object_create", project=proj, name="Hud", plugin="Text")
            await call("instance_add", project=proj, layout="Layout 1", object="Hud", x=10, y=10, width=300,
                       properties={"text": "Dodge!"})
            await call("events_add", project=proj, sheet="Event sheet 1", items=[
                {"type": "variable", "name": "Survived", "var_type": "number", "value": 0},
                {"conditions": [{"object": "System", "ace": "Every X seconds", "params": [0.5]}],
                 "actions": [{"object": "System", "ace": "Create object",
                              "params": {"Object to create": "Rock", "Layer": 0, "X": "random(854)", "Y": 10}},
                             {"object": "Rock", "ace": "Set angle", "params": [90]}]},
                {"conditions": [{"object": "System", "ace": "Every tick"}],
                 "actions": [{"object": "System", "ace": "Add to", "params": ["Survived", "dt"]},
                             {"object": "Hud", "ace": "Set text",
                              "params": ['"Survived: " & floor(Survived) & "s"']}]},
                {"conditions": [{"object": "Player", "ace": "On collision with another object", "params": ["Rock"]}],
                 "actions": [{"object": "System", "ace": "Restart layout"}]},
                {"conditions": [{"object": "Rock", "ace": "Is outside layout"}],
                 "actions": [{"object": "Rock", "ace": "Destroy"}]},
            ])
            res = await call("event_sheet_read", project=proj, sheet="Event sheet 1")
            print(res.content[0].text)
            if EDITOR:
                await call("editor_open", project=proj)
                await call("editor_dialogs", project=proj)
                await call("editor_export", project=proj, folder=str(WORK / "Dodge-html5"))
                shot = await call("editor_screenshot", project=proj)
                img = next(c for c in shot.content if getattr(c, "type", "") == "image")
                import base64
                (WORK / "editor.png").write_bytes(base64.b64decode(img.data))
                await call("editor_close", project=proj)


asyncio.run(main())
