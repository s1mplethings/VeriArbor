"""Export the installed official VeriArbor onboarding documents."""

import argparse
from importlib.resources import files
from pathlib import Path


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
