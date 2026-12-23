"""ALFWorld visual, single live Thor and upstream vision-DAGGER reducer."""

import base64
import io
import json
import os
from pathlib import Path
import random
import re
import subprocess

from .base import Session as Base, files, outcome, read, scene

ROOT = "alfworld/visual"
SETS = ("visual_eval",)
ENTRY = "AlfredThorEnv.Thor.get_results + evaluate_vision_dagger"
AGGREGATE_ENTRY = "alfworld.agents.eval.evaluate_vision_dagger.evaluate_vision_dagger"
REQUIRES = {"image"}
ENVIRONMENT_STEPS = 50
TYPES = {
    "pick_and_place_simple",
    "look_at_obj_in_light",
    "pick_clean_then_place_in_recep",
    "pick_heat_then_place_in_recep",
    "pick_cool_then_place_in_recep",
    "pick_two_obj_and_place",
}
BINARY = "thor-201909061227-Linux64"
EVAL_CONFIG = "configs/eval_config.yaml"


def scene_warnings(path, trajectory):
    """Static dataset diagnostics only. Neither file determines THOR success."""
    warnings = []
    game = path.with_name("game.tw-pddl")
    try:
        paired = read(game) if game.is_file() else None
    except (OSError, ValueError):
        paired = None
    if not isinstance(paired, dict) or paired.get("solvable") is not True:
        warnings.append("No paired solvable TextWorld game (THOR eligibility unchanged)")
    state = path.with_name("initial_state.pddl")
    target = trajectory.get("pddl_params", {}).get("object_target")
    if state.is_file() and target:
        try:
            initial = state.read_text().split("(:goal", 1)[0]
        except (OSError, UnicodeError):
            return warnings + ["Could not read the optional initial PDDL state"]
        placed = set(re.findall(r"\(inReceptacle\s+(" + re.escape(target) + r"_\S+)\s+", initial))
        needed = 2 if trajectory["task_type"] == "pick_two_obj_and_place" else 1
        if len(placed) < needed:
            warnings.append("Initial PDDL lacks target receptacle relations. Verify Oracle visibility")
    return warnings


def catalog(root, task_set, excluded, wanted=None, *, preview=False):
    data = root.parent / "data/alfworld/json_2.1.1"
    for split, mode in (("valid_seen", "eval_in_distribution"), ("valid_unseen", "eval_out_of_distribution")):
        if wanted is None:
            paths = sorted((data / split).glob("*/*/traj_data.json"))
        else:
            paths = []
            for task in wanted:
                parts = task.split("/")
                if len(parts) == 3 and parts[0] == split and not {"", ".", ".."}.intersection(parts):
                    paths.append(data / task / "traj_data.json")
        for path in paths:
            if not path.is_file():
                continue
            task = path.parent.relative_to(data).as_posix()
            trajectory = read(path)
            if "movable" in task or "Sliced" in task or trajectory["task_type"] not in TYPES:
                excluded[task] = "visual task filter"
                continue
            item = scene(
                task, split, files(root, [path, root / EVAL_CONFIG]), mode=mode, online=True,
            ) | {"modality": "image"}
            if preview:
                item["warnings"] = scene_warnings(path, trajectory)
            yield item


def requirements(root, env):
    binary = root.parent / "data/ai2thor/releases" / BINARY / BINARY
    issues = ([] if binary.exists() else ["Unity binary"]) + ([] if os.getenv("DISPLAY") else ["DISPLAY"])
    python = root / ".venv/bin/python"
    if python.is_file() and (root / EVAL_CONFIG).is_file():
        # PyYAML belongs to the upstream environment, not the collector.
        try:
            output = subprocess.check_output(
                [str(python), "-I", "-c", "import json,sys,yaml; print(json.dumps(yaml.safe_load(sys.stdin)))"],
                input=(root / EVAL_CONFIG).read_bytes(), timeout=10,
            )
            validate_eval_config(json.loads(output))
        except (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError, RuntimeError):
            issues.append("Invalid ALFWorld eval_config.yaml or PyYAML unavailable")
    return issues


def worker_env(root, cache):
    env = dict(
        DISPLAY=os.environ["DISPLAY"],
        LIBGL_ALWAYS_SOFTWARE="1",
        ALFWORLD_DATA=str(root.parent / "data/alfworld"),
    )
    if os.getenv("XAUTHORITY"):
        env["XAUTHORITY"] = os.environ["XAUTHORITY"]
    if cache:
        Path(cache).mkdir(parents=True, exist_ok=True)
        env["MESA_SHADER_CACHE_DIR"] = str(Path(cache).resolve())
    if (root.parent / "display").exists():
        env["LD_LIBRARY_PATH"] = str(root.parent / "display")
    return env


def validate_eval_config(config):
    # The upstream evaluation entry point selects AlfredThorEnv and the Oracle controller.
    controller = config["controller"]
    if controller["type"] != "oracle" or controller["load_receps"] is not False:
        raise RuntimeError("Expected ALFWorld evaluation Oracle with load_receps=false")
    env = config["env"]
    thor = env["thor"]
    if (env["task_types"] != [1, 2, 3, 4, 5, 6] or env["goal_desc_human_anns_prob"] != 0
            or (thor["screen_width"], thor["screen_height"]) != (300, 300)
            or thor["smooth_nav"] is not False):
        raise RuntimeError("Expected upstream ALFWorld task types, goals and THOR observation settings")
    if (config["general"]["training_method"] != "dagger"
            or config["dagger"]["training"]["max_nb_steps_per_episode"] != ENVIRONMENT_STEPS
            or "AlfredThorEnv" not in config["general"]["evaluate"]["envs"]
            or "oracle" not in config["general"]["evaluate"]["controllers"]):
        raise RuntimeError("Expected the upstream ALFWorld THOR Oracle evaluation protocol")


class Session(Base):
    description = (
        "Use one ALFWorld command as the action string. Read the next frame and feedback. Stop when done."
    )
    fixture = "look"

    def __init__(self, context, stack, simulator=None):
        self.simulator = simulator
        super().__init__(context, stack)

    def start(self):
        import numpy as np
        import yaml
        import alfworld.gen.constants as constants

        root = Path(os.environ["ALFWORLD_DATA"])
        constants.BUILD_PATH = str((root.parent / "ai2thor/releases" / BINARY / BINARY).resolve(strict=True))
        from alfworld.agents.environment.alfred_thor_env import AlfredThorEnv
        from alfworld.env.thor_env import ThorEnv

        if ThorEnv.__init__.__defaults__[4] != constants.BUILD_PATH:
            raise RuntimeError("Refusing automatic Unity download")
        random.seed(self.ctx["seed"])
        np.random.seed(self.ctx["seed"])
        self.config = yaml.safe_load(Path(EVAL_CONFIG).read_bytes())
        validate_eval_config(self.config)
        self.limit = self.config["dagger"]["training"]["max_nb_steps_per_episode"]
        self.env = AlfredThorEnv.Thor(None, train_eval=self.scene["mode"])
        # Keep only ThorEnv (Unity). init_env constructs the per-episode
        # expert and bookkeeping, reset restores the scene and controller.
        self.env.env = self.simulator
        self.env.init_env(self.config)
        if self.simulator is None:
            self.stack.callback(self.env.env.stop)
        self.env.env.task = None
        random.seed(self.ctx["seed"])
        np.random.seed(self.ctx["seed"])
        self.env.reset(str(root / "json_2.1.1" / self.task / "traj_data.json"))
        if not self.env.controller.receptacles or any(
            "closed" not in entry for entry in self.env.controller.receptacles.values()
        ):
            raise RuntimeError("Incomplete ALFWorld Oracle receptacle map")
        self.steps = []
        self.initial = self.observe(None)
        self.image = self.initial["image"]
        self.prompt = (
            self.description + " " + str(self.initial["feedback"]) + " " + str(self.initial["commands"])
        )

    def observe(self, action):
        from PIL import Image

        feedback, done, commands, won, rate, _ = self.env.get_results()
        frame = io.BytesIO()
        Image.fromarray(self.env.get_last_frame()[:, :, ::-1]).save(frame, format="PNG")
        image = dict(type="image", mimeType="image/png", data=base64.b64encode(frame.getvalue()).decode())
        self.steps.append(
            dict(
                action=action,
                done=bool(done),
                won=bool(won),
                goal_condition_success_rate=float(rate),
                feedback=feedback,
                commands=commands,
            )
        )
        return dict(feedback=feedback, commands=commands, image=image)

    def step(self, action):
        previous = self.env.env.last_event
        self.env.step(action)
        value = self.observe(action)
        event = self.env.env.last_event
        if event is not previous:
            meta = event.metadata
            self.steps[-1]["thor_action"] = meta.get("lastAction")
            self.steps[-1]["thor_success"] = meta.get("lastActionSuccess")
            if meta.get("errorMessage"):
                message = meta["errorMessage"].lower()
                self.steps[-1]["thor_error"] = next(
                    (code for code in ("object_not_found", "hand_object_collision")
                     if code.replace("_", " ") in message), "action_failed"
                )
        self.done = self.steps[-1]["done"] or len(self.steps) - 1 >= self.limit
        if self.done:
            self.termination_reason = "environment" if self.steps[-1]["done"] else "step_limit"
        return value

    def finalize(self, trace):
        rows = self.steps[1:]
        reason = getattr(self, "termination_reason", "agent_exit")
        online = (
            reduce_games([(self.task, rows)])
            if rows
            else outcome({"initial": self.steps[0]}, error="No visual step recorded")
        )
        if rows:
            online["native_metrics"] = dict(
                online["native_metrics"],
                terminal={k: rows[-1][k] for k in ("done", "won", "goal_condition_success_rate")},
            )
        return dict(config=self.config, steps=self.steps, termination=reason, online=online)


class RecordedGames:
    """Feed recorded, single-game batches to the unmodified official evaluation loop."""

    action_space = "generation"
    use_exploration_frame_feats = False
    report_frequency = 0

    def __init__(self, games):
        self.games = iter(games)
        self.observation_pool = self

    def reset(self):
        task, self.rows = next(self.games)
        self.index = 0
        self.max_nb_steps_per_episode = len(self.rows)
        return [""], {"extra.gamefile": [task + "/traj_data.json"], "admissible_commands": [[]]}

    def command_generation_greedy_generation(self, *args):
        return [self.rows[self.index]["action"]], None

    def step(self, actions):
        row = self.rows[self.index]
        self.index += 1
        return (
            [row["feedback"]],
            None,
            [row["done"]],
            {
                "won": [row["won"]],
                "admissible_commands": [row["commands"]],
                "goal_condition_success_rate": [row["goal_condition_success_rate"]],
            },
        )

    def get_task_and_obs(self, obs):
        return [""], obs

    def passthrough(self, value=None, *args):
        return value

    seed = eval = init = push_first_sight = finish_of_episode = passthrough
    get_frames = extract_visual_features = preprocess_action_candidates = preprocess_observation = passthrough


def reduce_games(games):
    from alfworld.agents.eval.evaluate_vision_dagger import evaluate_vision_dagger

    replay = RecordedGames(games)
    return outcome(evaluate_vision_dagger(replay, replay, len(games)))


def aggregate(members):
    return reduce_games([(m["task_id"], m["input"]["steps"][1:]) for m in members])
