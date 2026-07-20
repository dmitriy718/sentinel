from setuptools import find_packages, setup
from sentinel.version import __version__

setup(
    name="sentinel",
    version=__version__,
    packages=find_packages(),
    python_requires=">=3.10",
)
