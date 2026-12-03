"""Editable install fallback for older pip. Keep in sync with pyproject.toml."""

from setuptools import find_packages, setup

setup(
    name="c2-intent-classifier",
    version="0.1.0",
    description="MediGuard C2 semantic intent classifier",
    package_dir={"": "src"},
    packages=find_packages(where="src"),
    python_requires=">=3.11",
    install_requires=[
        "fastapi>=0.115",
        "uvicorn[standard]>=0.30",
        "pydantic>=2",
        "pydantic-settings>=2",
        "httpx>=0.27",
        "pyyaml>=6",
        "torch>=2.2",
        "transformers>=4.44",
        "safetensors>=0.4",
    ],
    extras_require={
        "similarity": [
            "chromadb>=0.5",
            "sentence-transformers>=3",
        ],
        "eval": ["scikit-learn>=1.3", "scipy>=1.11", "numpy>=1.26"],
        "training": ["datasets>=2.19", "accelerate>=0.30", "pandas>=2.0", "scikit-learn>=1.3"],
        "dev": ["pytest>=8", "jsonschema>=4", "scipy>=1.11"],
    },
)
