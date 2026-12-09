"""Export the installed official VeriArbor onboarding documents."""

import argparse
from importlib.resources import files
from pathlib import Path


PROJECT_WORK_INSTRUCTIONS = """You are working inside a project that grows through its own goals,
capabilities, implementation and evidence. Start from the assigned goal in its goal tree, the current
gap and the relevant capability interfaces. Current project facts take precedence over old conversation
and reports. Reuse a known Port through its actual entry point when its conditions hold. Explore
unknowns as needed. Research, implementation, combination, replacement and verification are the project's
work. As the product changes, update the meaningful capability and consumer relationships and retain
findings that will affect later decisions in the relevant project records. Work points to active work.
Choose ordinary methods and tools autonomously within the existing goal, permissions and resource limits.
Independent acceptance stays with the existing authority."""


DOCUMENTS = (
    ".agents/skills/veriarbor-usage/SKILL.md",
    ".agents/skills/veriarbor-openai/SKILL.md",
    "docs/templates/VERIARBOR_AGENTS.md",
    "docs/VERIARBOR_USAGE_ZH.md",
    "docs/VERI_GROWTH_MODEL.md",
    "docs/PROJECT_OVERVIEW_ZH.md",
    "docs/PROJECT_AGENT_BOUNDARY.md",
    "docs/CAPABILITY_GATES_AND_SKILLS.md",
    "examples/local-project.json",
)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="new directory for the installed documents")
    destination = parser.parse_args(argv).output
    resources = files("veriarbor").joinpath("_onboarding")
    # Read every member before creating the output, so an incomplete install writes nothing.
    contents = {name: resources.joinpath(*name.split("/")).read_bytes() for name in DOCUMENTS}
    destination.mkdir()
    for name, content in contents.items():
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(content)
    print(destination.resolve() / "docs/VERIARBOR_USAGE_ZH.md")


if __name__ == "__main__":
    main()
