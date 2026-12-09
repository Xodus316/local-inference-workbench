import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from agentic_build import game_art, game_review
from agentic_build.agents import opencode_config, ScriptedAgent, Task
from agentic_build.config import Sandbox
from agentic_build.models import Endpoint
from agentic_build.runner import CommandResult, DockerRunner, LocalRunner
from agentic_build.workflow import Run
from test_agentic_build import base_scripts, config, out, SPEC, write


class GameArtTests(unittest.TestCase):
    def test_normal_workflow_retains_selected_shape_and_checks_delivery(self):
        def plan(task):
            write(task,"SPEC.md",SPEC+'\n```svg\n<svg width="20" height="20"/>\n```')

        def artist(task):
            root = task.workspace
            if task.title == "Gather visual references":
                Image.new("RGB",(32,32),"blue").save(root/".agentic/out/reference.png")
                out(task,"art-research.json",{"images":[{"path":"reference.png","source":"https://example.org/tree",
                                                        "label":"Side profile"}]})
                return
            self.assertTrue((root/".agentic/in/art-reference-1.png").is_file())
            if task.title.startswith("Revise"):
                self.assertEqual((root/"tree.obj").read_text(),"first")
                shade = "green"
            else:
                (root/"tree.obj").write_text("second" if task.title.startswith("Refine") else "first")
                shade = "gray"
            Image.new("RGB",(32,32),shade).save(root/"tree.png")
            write(task,"game-art.json",json.dumps({"assets":{"tree":"tree.png"},"geometry":{"tree":"tree.obj"},
                                                   "studies":[{"label":"Profile study","path":"tree.png"}]}))

        class Runner(LocalRunner):
            def run(self,command,cwd,timeout):
                if command not in ("capture-scene","node .agentic/in/game_capture.cjs"):
                    return super().run(command,cwd,timeout)
                output = cwd/".agentic/out"
                for name in ("plan.png","frame-1.png","frame-2.png","frame-3.png"):
                    Image.new("RGB",(32,32),"gray").save(output/name)
                asset = cwd/"tree.png"
                receipt = {"tree.png":{"sha256":game_art.digest(asset),"drawn":True}} if asset.exists() else {}
                (output/"art-usage.json").write_text(json.dumps(receipt))
                return CommandResult(command,0,"")

        def review(run,phase,groups,question):
            return {"notes":{"first-pass":"SHAPE: REFINE","shape-refined":"KEEP: FIRST"}.get(phase,"Looks good"),
                    "model":"script","sheet":"study.jpg","seconds":0,"tokens_per_second":None}

        with TemporaryDirectory() as tmp, patch.object(game_review,"critique",side_effect=review):
            cfg = config()
            cfg.commands.capture_game = "capture-scene"
            agent = ScriptedAgent(base_scripts(planner=plan,game_artist=artist,
                plan_checker=lambda t:out(t,"plan_check.json",{"approved":True,"is_game":True,"modeled_game_assets":True})))
            run = Run.create(Path(tmp)/"run",cfg,"Render a tree",agent=agent,runner=Runner())
            result = run.execute()
            self.assertEqual(result["status"],"completed",result.get("error") or result.get("stop_reason"))
            self.assertEqual(agent.calls.count("game_artist"),4)
            self.assertEqual(result["shape_phase"],"first-pass")
            self.assertTrue(result["report"]["gates"]["game_art"]["passed"])
            self.assertIn("tree",json.loads((run.workspace.path/game_art.LOCK).read_bytes())["assets"])

    def test_geometry_review_requests_correction_and_selects_the_better_checkpoint(self):
        state = {"modeled_game_assets":True,"visual_evidence":{"first-pass":{"revision":"shape-one"}}}
        run = Mock()
        with patch.object(game_art,"saved",return_value={"geometry":{"tree":"trunk"}}):
            run._review_game_frames.return_value = "Branches too wide. SHAPE: REFINE"
            Run.step_game_feedback(run,state)
            self.assertEqual(state["next"],"game_shape_refine")
            run._review_game_frames.return_value = "Original matches the silhouette. KEEP: FIRST"
            Run.step_game_shape_review(run,state)
            self.assertEqual((state["shape_phase"],state["next"]),("first-pass","game_revision"))
            run.workspace.restore.assert_called_once()

    @unittest.skipUnless(os.getenv("GAME_ART_TEST_IMAGE"),"requires the Docker artist image")
    def test_blender_material_changes_preserve_shape_and_vertex_edits_change_it(self):
        with TemporaryDirectory(dir=os.getenv("GAME_ART_TEST_TEMP")) as tmp:
            cfg = config()
            cfg.sandbox = Sandbox(kind="docker",image=os.environ["GAME_ART_TEST_IMAGE"])
            runner = DockerRunner(cfg.sandbox)
            artist = Mock()
            artist.artist_image.return_value = cfg.sandbox.image
            run = Run.create(Path(tmp)/"run",cfg,"Board game",agent=artist,runner=runner)
            root = run.workspace.path
            for folder in ("in","out"):
                (root/".agentic"/folder).mkdir(parents=True,exist_ok=True)
            (root/"variants.py").write_text("""import bpy
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()/'.agentic/tools'))
from game_surface import mesh, patch
points, faces = patch(lambda u,v:(u,v,0), [(0,0,1),(1,0,1)], lift=.03)
assert abs(points[0][2]-.03)<1e-6
mesh('Curved trim', points, faces, thickness=.01)
obj=bpy.context.active_object
for stage in ('clay','paint','shape'):
    if stage=='paint':
        obj.data.materials.append(bpy.data.materials.new('Finish'))
    if stage=='shape':
        obj.data.vertices[0].co.z += 1
    bpy.ops.wm.save_as_mainfile(filepath=str(Path.cwd()/(stage+'.blend')))
""")
            rendered = runner.run("blender -b --factory-startup --python-exit-code 1 -P variants.py",root,60)
            self.assertTrue(rendered.passed,rendered.output)
            result = game_art.geometry_hashes(run,{k:k+".blend" for k in ("clay","paint","shape")})
            self.assertEqual(result["clay"],result["paint"])
            self.assertNotEqual(result["clay"],result["shape"])

    def test_approved_companion_must_still_be_drawn_and_cannot_revert(self):
        def version(content, drawn=True):
            return {"assets":{"companion":{"file":"art/tower.png","sha256":content,"drawn":drawn}}}
        with self.assertRaisesRegex(game_art.AssetMismatch,"lost"):
            game_art.verify(version("new"),version("new",False))
        with self.assertRaisesRegex(game_art.AssetMismatch,"approved version"):
            game_art.verify(version("new"),version("old"),history=[version("old")])
        game_art.verify(version("new"),version("newer"),history=[version("old")])
        with self.assertRaisesRegex(game_art.AssetMismatch,"geometry"):
            game_art.verify({"geometry":{"tower":"a"}},{"geometry":{"tower":"b"}})

    def test_artist_research_tools_are_scoped(self):
        cfg = config()
        task = Task("game_artist","art","",Path("."),{},False,60,10,Path("log"),
                    "m",cfg.models["m"],Endpoint("http://localhost","test",None),{"web_research":True})
        self.assertEqual(opencode_config(task)["permission"]["websearch"],"allow")
        self.assertEqual(opencode_config(task)["permission"]["webfetch"],"allow")
        task.role = "tester"
        self.assertNotIn("webfetch", opencode_config(task)["permission"])
        task.role = "game_artist"
        task.extra["web_research"] = False
        self.assertNotIn("websearch", opencode_config(task)["permission"])

    @unittest.skipUnless(os.getenv("GAME_ART_TEST_IMAGE"),"requires a Docker browser game image")
    def test_real_replay_replaces_only_one_piece_and_detects_preloaded_stale_art(self):
        with TemporaryDirectory(dir=os.getenv("GAME_ART_TEST_TEMP")) as tmp:
            cfg = config()
            cfg.sandbox = Sandbox(kind="docker",image=os.environ["GAME_ART_TEST_IMAGE"])
            run = Run.create(Path(tmp)/"run",cfg,"Board game",runner=DockerRunner(cfg.sandbox))
            root = run.workspace.path
            for folder in ("in","out"):
                (root/".agentic"/folder).mkdir(parents=True,exist_ok=True)
            scene = """<canvas width=300 height=200></canvas><script>
const ctx=document.querySelector('canvas').getContext('2d');
Promise.all(['pawn','tower','spare'].map(async n=>{
 const im=new Image(); im.src=n+'.png'; await im.decode(); return im
})).then(([pawn,tower,spare])=>{
 function render(){ctx.drawImage(pawn,20,20);ctx.drawImage(tower,150,20);requestAnimationFrame(render)}
 render()
});</script>"""
            (root/"index.html").write_text(scene)
            for name, color in [("pawn","red"),("tower","gold"),("spare","gray")]:
                Image.new("RGB",(72,72),color).save(root/(name+".png"))
            (root/"game-art.json").write_text(json.dumps({"assets":{"pawn":"pawn.png","tower":"tower.png"}}))
            locked = {k:{"file":k+".png","sha256":game_art.digest(root/(k+".png")),"drawn":True}
                      for k in ("pawn","tower")}
            (root/game_art.LOCK).write_text(json.dumps({"assets":locked,"geometry":{}}))
            run.state["art_targets"] = ["pawn"]
            replay = {"entry":"index.html","shots":[{"label":n,"actions":[{"kind":"wait","ms":160}]}
                                                     for n in ("Open","Move","Settle")]}
            game_review.capture(run,"baseline",replay=replay)
            Image.new("RGB",(72,72),"green").save(root/"pawn.png")
            frames = game_review.capture(run,"first-pass",replay=replay)
            clips = game_art.compare(run,replay,"first-pass",frames)
            self.assertEqual([c["asset"] for c in clips],["pawn"])
            with Image.open(run.dir/clips[0]["path"]) as im:
                self.assertNotEqual(im.getpixel((24,48)),im.getpixel((664,48)))
                self.assertEqual(im.getpixel((78,48)),im.getpixel((718,48)))
            (root/"index.html").write_text(scene.replace("drawImage(tower","drawImage(spare"))
            with self.assertRaisesRegex(game_review.ReplayInputError,"lost previously used art for tower"):
                game_review.capture(run,"revised",replay=replay)
            (root/"index.html").write_text(scene)
            Image.new("RGB",(72,72),"black").save(root/"tower.png")
            with self.assertRaisesRegex(game_review.ReplayInputError,"approved version of tower"):
                game_review.capture(run,"revised",replay=replay)
