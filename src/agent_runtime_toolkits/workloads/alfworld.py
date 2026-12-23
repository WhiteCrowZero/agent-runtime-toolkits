"""ALFWorld visual, single live Thor and upstream vision-DAGGER reducer."""

import base64
import io
import os
from pathlib import Path
import random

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


def catalog(root, task_set, excluded, wanted=None):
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
            if "movable" in task or "Sliced" in task or read(path)["task_type"] not in TYPES:
                excluded[task] = "visual task filter"
                continue
            yield scene(
                task, split, files(root, [path, root / "configs/base_config.yaml"]), mode=mode, online=True
            ) | {"modality": "image"}


def requirements(root, env):
    binary = root.parent / "data/ai2thor/releases" / BINARY / BINARY
    return ([] if binary.exists() else ["Unity binary"]) + ([] if os.getenv("DISPLAY") else ["DISPLAY"])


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


def configure_oracle(controller, config, options):
    # Thor constructs a fresh controller on reset. Keep the upstream defaults
    # unless the experiment explicitly selects a different observation setup.
    if config["type"] != "oracle" or not hasattr(controller, "use_gt_relations"):
        raise RuntimeError("Observation options require the ALFWorld Oracle controller")
    if options.get("use_gt_relations"):
        controller.use_gt_relations = True
    if "carrying_horizon" in options:
        navigate = controller.navigate

        def navigate_with_inventory(location):
            angle = options["carrying_horizon"]
            if not controller.inventory or location["action"] != "TeleportFull" or location["horizon"] == angle:
                return navigate(location)
            event = navigate(dict(location, horizon=angle))
            # A held object can collide with tall furniture. Retry only a
            # rejected teleport, at the original pose, never force a move.
            if (not event.metadata["lastActionSuccess"]
                    and "hand object collision" in event.metadata.get("errorMessage", "")):
                controller.horizon_fallback = True
                return navigate(location)
            return event

        controller.navigate = navigate_with_inventory
    config.update(options)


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
        self.config = yaml.safe_load(Path("configs/base_config.yaml").read_bytes())
        self.limit = self.config["dagger"]["training"]["max_nb_steps_per_episode"]
        if self.limit != ENVIRONMENT_STEPS:
            raise RuntimeError("Expected the native 50-step ALFWorld episode limit")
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
        if options := self.scene.get("oracle"):
            configure_oracle(self.env.controller, self.config["controller"], options)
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
        controller = self.env.controller
        controller.horizon_fallback = False
        previous = self.env.env.last_event
        self.env.step(action)
        value = self.observe(action)
        event = self.env.env.last_event
        if controller.horizon_fallback:
            self.steps[-1]["horizon_fallback"] = "hand_object_collision"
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
