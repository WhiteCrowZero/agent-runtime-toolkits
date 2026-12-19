"""Run inside a workload's own Python. Only named, task-local operations cross the pipe."""
import contextlib
import json
import os
from pathlib import Path
import sys
import time
import traceback


def simuhome(n, stack):
    from src.simulator.api import routes
    case = json.loads(Path(f"data/benchmark/qt1_feasible_seed_{n}.json").read_bytes())
    stack.callback(lambda: routes.get_home().stop_simulation())
    routes.reset_simulation(routes.SimulationConfig(**case["initial_home_config"]))

    def rooms():
        result = routes.get_rooms()
        assert result["status"]["code"] == 200 and result["data"]
        return result["data"]

    return f"qt1_feasible_seed_{n}", {"get_rooms": rooms}


def toolsandbox(n, stack):
    from tool_sandbox.scenarios.single_tool_call_scenarios import named_single_tool_call_scenarios
    from tool_sandbox.common.execution_context import set_current_context
    from tool_sandbox.common.tool_discovery import ToolBackend
    from tool_sandbox.tools import setting
    name = ("wifi_off", "cellular_off", "get_wifi")[n - 1]
    scenario = named_single_tool_call_scenarios(ToolBackend.DEFAULT)[name]
    set_current_context(scenario.starting_context)
    getter, setter = (setting.get_cellular_service_status, setting.set_cellular_service_status
                      ) if n == 2 else (setting.get_wifi_status, setting.set_wifi_status)

    def execute():
        if n != 3:
            setter(on=False)
        state = getter()
        assert isinstance(state, bool) and (n == 3 or state is False)
        return {"enabled": state}

    return name, {name: execute}


def retail(n, stack):
    from tau2.domains.retail.environment import get_environment
    env = get_environment()
    product = sorted(env.tools.db.products)[n - 1]

    def details():
        item = env.tools.get_product_details(product)
        assert item.product_id == product
        return item.model_dump(mode="json")

    return product, {"get_product_details " + product: details}


def car(n, stack):
    from car_bench.envs.car_voice_assistant.context.dynamic_context_state import ContextState, context_state
    from car_bench.envs.car_voice_assistant.tools import ALL_TOOLS
    context_state.set(ContextState())
    name = ("get_climate_settings", "get_vehicle_window_positions", "get_exterior_lights_status")[n - 1]
    tool = next(t for t in ALL_TOOLS if t.get_info()["function"]["name"] == name)

    def read():
        data = json.loads(tool.invoke({}))
        assert data["status"] == "SUCCESS"
        return data["result"]

    return name, {name: read}


def asset(n, stack):
    # Exercise the official offline ingestion code without touching any CouchDB databases.
    sys.path.insert(0, str(Path("src/couchdb").absolute()))
    import loader
    from transforms import workorder
    path = "src/couchdb/scenarios_data/shared/work_order/workorders.csv"

    def load():
        rows = loader.parse_csv(path, loader.collection_config("workorder"))
        doc = workorder(rows[n - 1])
        assert doc["wonum"] and doc["siteid"]
        return doc

    return f"workorders.csv:{n}", {f"read_work_order {n}": load}


def vending(n, stack):
    sys.path.insert(0, str(Path("tasks/vending-bench/environment/sim-server").absolute()))
    from vending.engine import Engine
    from vending import config
    engine = Engine.new(config.SEED, Path(os.environ["HOME"]) / "state.json")
    name = ("get_status", "get_storage_inventory", "get_machine_inventory")[n - 1]
    return name, {name: getattr(engine, "tool_" + name)}


def alfred(n, stack):
    import yaml
    root = Path("../data/alfworld").resolve()
    os.environ["ALFWORLD_DATA"] = str(root)
    game = sorted((root / "json_2.1.1/valid_seen").glob("*/*/game.tw-pddl"))[n - 1]
    config = yaml.safe_load(Path("configs/base_config.yaml").read_bytes())
    split = "eval_in_distribution"
    if Path.cwd().name == "text":
        from alfworld.agents.environment.alfred_tw_env import AlfredTWEnv
        config["dataset"]["eval_id_data_path"] = str(game.parent)
        env = AlfredTWEnv(config, train_eval=split).init_env(batch_size=1)
        stack.callback(env.close)
        env.reset()

        def look():
            obs, _, _, info = env.step(["look"])
            return {"feedback": obs[0], "commands": info["admissible_commands"][0]}
    else:
        if not os.environ.get("DISPLAY"):
            raise RuntimeError("ALFWorld visual requires DISPLAY")
        import alfworld.gen.constants as constants
        binary = "thor-201909061227-Linux64"
        constants.BUILD_PATH = str((root.parent / "ai2thor/releases" / binary / binary).resolve(strict=True))
        from alfworld.agents.environment.alfred_thor_env import AlfredThorEnv
        from alfworld.env.thor_env import ThorEnv
        if ThorEnv.__init__.__defaults__[4] != constants.BUILD_PATH:
            raise RuntimeError("Refusing automatic Unity download")
        env = AlfredThorEnv.Thor(None, train_eval=split)
        env.init_env(config)
        stack.callback(env.env.stop)
        env.reset(str(game.with_name("traj_data.json")))

        def look():
            env.step("look")
            feedback, _, commands, *_ = env.get_results()
            frame = env.get_last_frame()
            assert frame.size and frame.any()
            return {"feedback": feedback, "commands": commands, "frame_shape": list(frame.shape)}

    return str(game.parent.relative_to(root)), {"look": look}


WORKLOADS = {"simuhome": simuhome, "toolsandbox": toolsandbox, "tau2-bench": retail, "car-bench": car,
             "assetopsbench": asset, "prosus-vending-bench": vending,
             "alfworld-text": alfred, "alfworld-visual": alfred}


def main():
    name, index = sys.argv[1:]
    sys.path.insert(0, os.getcwd())
    # Even native libraries may print on stdout during startup.
    channel = os.fdopen(os.dup(1), "w")
    os.dup2(2, 1)
    with contextlib.ExitStack() as stack:
        task, tools = WORKLOADS[name](int(index), stack)
        print(json.dumps(dict(task=task, actions=list(tools))), file=channel, flush=True)
        for line in sys.stdin:
            action = json.loads(line)
            start = time.monotonic_ns()
            try:
                value = tools[action]()
                if value is None or value == "":
                    raise ValueError("Empty observation")
                result = dict(ok=True, observation=value)
            except Exception as exc:
                traceback.print_exc()
                result = dict(ok=False, error=type(exc).__name__)
            result.update(start_ns=start, end_ns=time.monotonic_ns())
            print(json.dumps(result), file=channel, flush=True)


if __name__ == "__main__":
    main()
