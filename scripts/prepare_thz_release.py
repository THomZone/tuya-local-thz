"""Apply the THZ device profiles to a verified upstream checkout."""

import argparse
import ast
import json
from pathlib import Path
import re

import yaml


COMPONENT = Path("custom_components/tuya_local")
DEERMA = "deerma_demf955w_humidifier.yaml"
THERMEX = "thermex_if50v_waterheater.yaml"
BRAND = "Tuya Local THZ"
REPOSITORY = "https://github.com/THomZone/tuya-local-thz"
VERSION = re.compile(r"[0-9]{4}\.[0-9]{1,2}\.[0-9]+")


class IndentedDumper(yaml.SafeDumper):
    def increase_indent(self, flow=False, indentless=False):
        return super().increase_indent(flow, indentless=False)


def fail(message):
    raise SystemExit(message)


def load_profile(path):
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("entities"), list):
        fail(f"Invalid device profile: {path.name}")
    return data


def config_schema(component):
    tree = ast.parse((component / "config_flow.py").read_text(encoding="utf-8"))
    handler, = (node for node in tree.body
                if isinstance(node, ast.ClassDef) and node.name == "ConfigFlowHandler")
    keys = {"VERSION", "MINOR_VERSION"}
    values = {}
    for node in handler.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id in keys:
                value = ast.literal_eval(node.value)
                if type(value) is not int or target.id in values:
                    fail("Tuya Local config entry schema could not be verified")
                values[target.id] = value
    if values.keys() != keys:
        fail("Tuya Local config entry version fields changed")
    return values


def keep_deerma(reference, devices):
    source = reference / DEERMA
    profile = load_profile(source)
    product, = profile["products"]
    for other in devices.glob("*.yaml"):
        if other.name != DEERMA and product["id"] in other.read_text(encoding="utf-8"):
            fail(f"Upstream already lists Deerma in {other.name}. Review the profiles.")
    target = devices / DEERMA
    if target.exists() and load_profile(target) != profile:
        fail("Upstream added a different Deerma profile. Review the differences.")
    target.write_bytes(source.read_bytes())


def keep_thermex(reference, devices):
    source = load_profile(reference / THERMEX)
    core, diagnostics, power, heating_mode = source["entities"]
    if (power.get("entity"), power.get("name"), heating_mode.get("entity"),
            heating_mode.get("name")) != ("switch", "Power", "select", "Heating mode"):
        fail("The reference Thermex controls were changed")
    path = devices / THERMEX
    candidate = load_profile(path)
    if [entity for entity in candidate["entities"] if entity.get("entity") in
            {"water_heater", "binary_sensor"}] != [core, diagnostics]:
        fail("Upstream changed the Thermex temperature, mode or diagnostic mapping")
    if any(product not in candidate.get("products", []) for product in source["products"]):
        fail("Upstream changed the Thermex product list. Review the differences.")
    missing = []
    for expected in (power, heating_mode):
        same_name = [item for item in candidate["entities"] if item.get("name") == expected["name"]]
        if not same_name:
            missing.append(expected)
        elif same_name != [expected]:
            fail(f"Upstream Thermex has a different {expected['name']} control")
    if missing:
        fragment = yaml.dump(missing, Dumper=IndentedDumper, sort_keys=False, allow_unicode=True)
        text = path.read_text(encoding="utf-8").rstrip() + "\n"
        path.write_text(text + "".join("  " + line for line in fragment.splitlines(keepends=True)),
                        encoding="utf-8", newline="\n")
    candidate["entities"].extend(missing)
    if load_profile(path) != candidate:
        fail("The built Thermex profile did not round-trip")


def update_metadata(reference, candidate, upstream, tag):
    manifest_path = candidate / COMPONENT / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("domain") != "tuya_local" or manifest.get("version") != upstream:
        fail("The upstream manifest does not match the verified release")
    manifest.update(name=BRAND, codeowners=["@THomZone"], documentation=REPOSITORY, version=tag)
    manifest_path.write_text(json.dumps(manifest, indent=4, ensure_ascii=False) + "\n",
                             encoding="utf-8", newline="\n")
    path = candidate / "hacs.json"
    metadata = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(metadata.get("homeassistant"), str):
        fail("The upstream Marketplace minimum Home Assistant version is missing")
    metadata["name"] = BRAND
    path.write_text(json.dumps(metadata, indent=4, ensure_ascii=False) + "\n",
                    encoding="utf-8", newline="\n")
    update_readme(reference, candidate)
    path = candidate / "DEVICES.md"
    devices = path.read_text(encoding="utf-8")
    entry = "- Deerma DEM-F955W humidifier"
    anchor = "- Clofte Duo 400 humidifier\n"
    if entry not in devices:
        if devices.count(anchor) != 1:
            fail("Cannot insert Deerma into the upstream device list")
        path.write_text(devices.replace(anchor, f"{anchor}{entry}\n", 1),
                        encoding="utf-8", newline="\n")


def update_readme(reference, candidate):
    start = "<!-- THZ README -->"
    end = "<!-- /THZ README -->"
    ref = (reference / "README.md").read_text(encoding="utf-8")
    if ref.count(start) != 1 or ref.count(end) != 1:
        fail("The THZ README section could not be found")
    section = ref[ref.index(start):ref.index(end) + len(end)]
    path = candidate / "README.md"
    upstream = path.read_text(encoding="utf-8")
    readme, count = re.subn(r"(?m)^Please report any[^\n]*\n\[Many others\][^\n]*",
                           lambda _: section, upstream)
    if count != 1:
        fail("The upstream README header changed. Update the THZ instructions.")
    readme = readme.replace("owner=make-all&repository=tuya-local&category=integration",
                           "owner=THomZone&repository=tuya-local-thz&category=integration")
    path.write_text(readme, encoding="utf-8", newline="\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("upstream")
    parser.add_argument("tag")
    args = parser.parse_args()
    if not VERSION.fullmatch(args.upstream) or args.tag != f"{args.upstream}.1":
        fail("Unexpected release version")
    if args.reference.resolve() == args.candidate.resolve():
        fail("Build the release in a separate checkout")
    reference = args.reference / COMPONENT
    candidate = args.candidate / COMPONENT
    if config_schema(reference) != config_schema(candidate):
        fail("Tuya Local config entry schema changed. Review migration and rollback before publishing.")
    devices = candidate / "devices"
    keep_deerma(reference / "devices", devices)
    keep_thermex(reference / "devices", devices)
    update_metadata(args.reference, args.candidate, args.upstream, args.tag)
    print(f"Retained Deerma and Thermex profiles for {args.tag}")


if __name__ == "__main__":
    main()
