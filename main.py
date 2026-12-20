"""OpenAI agent loop for an SO-101 arm through RUA.

Each turn: observe the robot (state + camera images), ask the model, run the
tool calls it makes, and repeat until it stops calling tools or a safety
signal ends the run. Speed, timing and tag settings come from robot.toml.
"""

import argparse
import asyncio
import base64
import json
import os
from dataclasses import replace
from pathlib import Path

from openai import AsyncOpenAI

from hebbian_rua import RobotTools, filter_job_actions
from hebbian_rua.client.contract.server_api import ArmMode
from hebbian_rua.client.llm.openai import OpenAIRobotTools
from hebbian_rua.client.rua_client import RuaClient

import config as config_file
import tags

INSTRUCTIONS = """\
You control one SO-101 arm with a gripper. Use the robot tools to carry out
the user's task. Pose targets are in the world frame: +X forward, +Y left,
+Z up. Preview a pose before moving when you are unsure it is reachable.
After each action you receive fresh arm state and camera images; use them
to check the result. When the task is done, or cannot be done, reply with a
short summary and no tool calls.

Items on the table carry ArUco tags (square black-and-white markers). To
check which tags are visible, call detect_tags. Trust its result over your
own reading of the image: an empty tag list means no tag is visible.
"""

SORT_TASK = """\
Sort the tagged items, in two phases.

Phase 1, visible tags: call detect_tags with no camera. For each tag it finds
whose category has a zone, move that item to the zone, one item at a time,
unless the images show it is already there. Leave items of every other
category where they are. Call detect_tags again after each move.

Phase 2, hidden tags: once nothing visible is left to move, look at not_seen.
Only items whose category has a zone need finding; if none are left in
not_seen, you are done. Otherwise find a table item with no visible tag that
looks like one of them, gently tip it onto another face, and call detect_tags. When its tag shows,
handle it as in phase 1. Give up on an item after 3 flips. Fragile items are
easy to break: flip them slowly and never drop them.

When no item is left to move or flip, reply with a summary of what you moved,
what you left alone and what you could not find.
"""


class LimitedRobotTools(RobotTools):
    """RobotTools that applies the robot.toml limits to every call before it runs."""

    config: dict

    def limit_call(self, call):
        args = call.arguments
        if call.name == "run_job" and isinstance(args, dict) and isinstance(args.get("steps"), list):
            return replace(call, arguments={**args, "steps": [self.limit_step(s) for s in args["steps"]]})
        if call.name == "observe_robot" and isinstance(args, dict) and "wait_seconds" in args:
            cap = self.config["observation"].get("max_model_wait_seconds", 10)
            return replace(call, arguments={**args, "wait_seconds": min(args["wait_seconds"], cap)})
        return call

    def limit_step(self, step):
        if not isinstance(step, dict) or "goal" not in step:
            return step  # Gripper-only and other steps pass through.
        motion = self.config["motion"]
        step = dict(step)
        for name in config_file.MOTION_CAPS:
            if name in motion:
                step[name] = min(step.get(name) or motion[name], motion[name])
        floor = motion.get("min_move_seconds", 0)
        if floor and not step.get("waypoints"):
            step["at_seconds"] = max(step.get("at_seconds") or 0, floor)
        return step

    async def execute(self, calls, wrap=None, **kwargs):
        return await super().execute([self.limit_call(c) for c in calls], wrap, **kwargs)


def sorting_text(config: dict) -> str:
    """Describe the tagged items, their categories and drop zones for the model."""
    tag = config["tags"]
    items = [
        f"- tag {tag_id}: {tag['labels'].get(tag_id, 'unnamed item')} "
        f"({tag['category_of'].get(tag_id, 'uncategorized')})"
        for tag_id in sorted({*tag["labels"], *tag["category_of"]})
    ]
    zones = config["sort"]["zones"]
    lines = []
    for category, zone in zones.items():
        line = f"- {category}: move to {zone['description']}"
        if zone.get("position_mm"):
            line += f"; drop above position_mm {zone['position_mm']}"
        if zone.get("instructions"):
            line += f". {zone['instructions']}"
        lines.append(line)
    for category in sorted({*tag["category_of"].values(), "uncategorized"} - set(zones)):
        lines.append(f"- {category}: leave where it is")
    text = ""
    if items:
        text += "\nTagged items:\n" + "\n".join(items)
    if lines:
        text += "\nWhat to do with each category:\n" + "\n".join(lines)
    return text


def image_message(text: str, cameras: dict[str, bytes]) -> dict:
    content = [{"type": "input_text", "text": text}]
    for name, jpeg in cameras.items():
        content.append({"type": "input_text", "text": f"Camera: {name}"})
        content.append(
            {
                "type": "input_image",
                "image_url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode(),
                "detail": "auto",
            }
        )
    return {"role": "user", "content": content}


def must_stop(results) -> bool:
    return any(
        r.halt or (r.interrupted and not r.needs_fresh_observation) or r.motion_outcome_uncertain
        for r in results
    )


async def find_counted_tag(server, detector: tags.TagDetector, cameras: list[str]) -> str | None:
    """Return a description of the first counted tag any camera sees, or None."""
    for camera in cameras:
        found = (await detector.detect_camera(server, camera)).get("tags")
        if found:
            seen = ", ".join(f"{t['id']} ({t['item']})" for t in found)
            return f"{seen} on {camera}"
    return None


async def run_calls(server, robot, detector, calls, observation, tag_cameras: list[str]):
    """Run detect_tags locally and everything else on the robot. Returns (outputs, robot results)."""
    robot_calls = [c for c in calls if c.name != tags.TOOL_NAME]
    results = await robot.execute(robot_calls, expected_revisions=observation.revisions) if robot_calls else []
    outputs = {r.call.call_id: (f"Error: {r.text}" if r.is_error else r.text) for r in results}
    for call in calls:
        if call.name == tags.TOOL_NAME:
            outputs[call.call_id] = await tags.run_tool(server, detector, call.arguments, tag_cameras)
    return outputs, results


async def run(task: str, cameras: list[str], arm_name: str | None, record: bool, config: dict) -> None:
    agent = config["agent"]
    tag = config["tags"]
    settle = config["observation"].get("settle_seconds", 0)

    async with RuaClient(bearer_token=os.environ.get("RUA_API_TOKEN")) as server:
        arm_name = await server.resolve_arm_name(arm_name)
        async with server.session(record=record):
            arm = server.arm(arm_name)
            if (await arm.state()).mode != ArmMode.holding:
                enabled = await arm.enable()
                if not enabled.completed:
                    raise RuntimeError(f"Could not enable the arm: {enabled}")

            base = LimitedRobotTools(server, arm_name, cameras)
            base.config = config
            robot = base.map_tools(filter_job_actions(lambda action: action != "joints"))
            adapter = OpenAIRobotTools(robot)
            detector = tags.TagDetector(
                tag["family"], tag["tag_ids"], tag["ignore_ids"], tag["labels"], tag["category_of"]
            )
            instructions = (
                INSTRUCTIONS + sorting_text(config) + "\nRobot context: " + json.dumps(await robot.context())
            )
            tools = [*adapter.tools, tags.tool_spec(sorted({*tag["cameras"], *cameras}))]

            pending = [{"role": "user", "content": task}]
            previous_id = None
            async with AsyncOpenAI() as client:
                for turn in range(1, agent["max_turns"] + 1):
                    await asyncio.sleep(settle)

                    if tag["stop_on_detect"] and (seen := await find_counted_tag(server, detector, tag["cameras"])):
                        print(f"Tag detected: {seen}. Task complete.")
                        return

                    observation = await adapter.observe(wait_for_recovery=True)
                    pending.append(observation.message)
                    response = await client.responses.create(
                        model=agent["model"],
                        instructions=instructions,
                        tools=tools,
                        input=pending,
                        previous_response_id=previous_id,
                        store=True,
                    )
                    if response.status != "completed":
                        raise RuntimeError(f"OpenAI response {response.status}")
                    previous_id = response.id

                    calls = adapter.tool_calls(response)
                    print(f"[turn {turn}] " + (", ".join(c.name for c in calls) or "no tool calls"))
                    if response.output_text:
                        print(f"  model: {response.output_text}")
                    if not calls:
                        return

                    outputs, results = await run_calls(server, robot, detector, calls, observation, tag["cameras"])
                    for call in calls:
                        print(f"  {call.name}: {outputs[call.call_id][:160]}")

                    pending = [
                        {"type": "function_call_output", "call_id": c.call_id, "output": outputs[c.call_id]}
                        for c in calls
                    ]
                    pending += [
                        image_message(f"Images requested by tool call {r.call.call_id}.\n{r.text}", r.cameras)
                        for r in results
                        if r.cameras
                    ]
                    if must_stop(results):
                        print("Stopping: a tool reported a halt, interruption or uncertain motion.")
                        return
                print(f"Reached {agent['max_turns']} turns without finishing.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("task", nargs="?", default=SORT_TASK, help="What the robot should do (default: sort)")
    parser.add_argument("--camera", action="append", default=[], help="Camera to show the model; repeatable")
    parser.add_argument("--arm", help="Arm name; defaults to the robot's only arm")
    parser.add_argument("--no-record", action="store_true", help="Start the session without recording")
    parser.add_argument("--config", type=Path, default=config_file.DEFAULT_PATH, help="Settings file")
    parser.add_argument(
        "--find-tag", type=int, action="append", metavar="ID",
        help="End the run as soon as a camera sees this tag ID; repeatable",
    )
    args = parser.parse_args()

    config = config_file.load(args.config)
    if args.find_tag:
        config["tags"]["tag_ids"] = args.find_tag
        config["tags"]["stop_on_detect"] = True
    asyncio.run(run(args.task, args.camera, args.arm, record=not args.no_record, config=config))


if __name__ == "__main__":
    main()
