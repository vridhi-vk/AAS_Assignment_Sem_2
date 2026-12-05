from pathlib import Path
import yaml

# Locate the project directory
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Locate the configuration file
config_path = PROJECT_ROOT / "config" / "metrics_config.yaml"

# Load the YAML configuration
with config_path.open("r", encoding="utf-8") as file:
    metrics = yaml.safe_load(file)

# Display configuration details
print("=" * 50)
print("AAS ASSIGNMENT - METRICS CONFIGURATION")
print("=" * 50)

print("Configuration version:", metrics["metrics_version"])

print("\nNon-functional targets:")

for metric, target in metrics["non_functional"].items():
    print(f"{metric}: {target}")

print("\nConfiguration loaded successfully!")