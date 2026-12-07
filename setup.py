"""Include current onboarding documents in the wheel without maintaining copies."""

from pathlib import Path
import runpy
from shutil import copyfile

from setuptools import setup
from setuptools.command.build_py import build_py


class BuildWithOnboarding(build_py):
    def run(self):
        super().run()
        root = Path(__file__).resolve().parent
        documents = runpy.run_path(str(root / "src/veriarbor/onboarding.py"))["DOCUMENTS"]
        for name in documents:
            target = Path(self.build_lib) / "veriarbor/_onboarding" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            copyfile(root / name, target)


setup(cmdclass={"build_py": BuildWithOnboarding})
