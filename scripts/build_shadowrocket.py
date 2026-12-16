#!/usr/bin/env python3
"""Build a Shadowrocket config from this repository's classical providers and
the third-party rule sets recorded in policy/routing.yaml."""

from pathlib import Path

import yaml

from dns_policy import load_policy, shadowrocket_general, shadowrocket_hosts


ROOT = Path(__file__).resolve().parents[1]
PROVIDERS = ROOT / "rules" / "classical"
OUTPUT = ROOT / "shadowrocket" / "ruleproviders.conf"
PLAIN_OUTPUT = ROOT / "shadowrocket" / "ruleproviders-plain.conf"
UPDATE_URL = "https://raw.githubusercontent.com/jarvisluk/clash-rule-providers/main/shadowrocket/ruleproviders.conf"
PLAIN_UPDATE_URL = "https://raw.githubusercontent.com/jarvisluk/clash-rule-providers/main/shadowrocket/ruleproviders-plain.conf"

ROUTING = ROOT / "policy" / "routing.yaml"
SUPPORTED = {"DOMAIN", "DOMAIN-SUFFIX", "DOMAIN-KEYWORD", "IP-CIDR", "IP-CIDR6", "DST-PORT"}
PROXY_GROUP_NAME = "🚀 节点选择"
FALLBACK_GROUP_NAME = "♻️ 自动兜底"
ALL_URL_TEST_GROUP_NAME = "⚡ 全部测速"
ALL_NODES_REGEX = "^(?!.*(剩余|到期|流量|官网|重置|套餐|GB|Expire|Traffic)).*$"
URL_TEST_URL = "http://www.gstatic.com/generate_204"
AGGREGATED_GROUPS = [
    ("🇯🇵 NRT-HY2", "JP-NRT-.*-HY2$"),
    ("🇯🇵 NRT-TUIC", "JP-NRT-.*-TUIC$"),
    ("🇯🇵 NRT-AnyTLS", "JP-NRT-.*-AnyTLS$"),
    ("🇯🇵 NRT-Reality", "JP-NRT-.*-Reality$"),
    ("🇯🇵 NRT-全部", "JP-NRT-"),
    ("🇺🇸 PHX-HY2", "US-PHX-.*-HY2$"),
    ("🇺🇸 PHX-TUIC", "US-PHX-.*-TUIC$"),
    ("🇺🇸 PHX-AnyTLS", "US-PHX-.*-AnyTLS$"),
    ("🇺🇸 PHX-Reality", "US-PHX-.*-Reality$"),
    ("🇺🇸 PHX-全部", "US-PHX-"),
]


def shadowrocket_proxy_groups() -> list[str]:
    select_members = [
        FALLBACK_GROUP_NAME,
        ALL_URL_TEST_GROUP_NAME,
        "🇯🇵 NRT-全部",
        "🇯🇵 NRT-HY2",
        "🇯🇵 NRT-TUIC",
        "🇯🇵 NRT-AnyTLS",
        "🇯🇵 NRT-Reality",
        "🇺🇸 PHX-全部",
        "🇺🇸 PHX-HY2",
        "🇺🇸 PHX-TUIC",
        "🇺🇸 PHX-AnyTLS",
        "🇺🇸 PHX-Reality",
        "PROXY",
    ]
    lines = [
        "[Proxy Group]",
        f"{PROXY_GROUP_NAME} = select,{','.join(select_members)},policy-select-name={FALLBACK_GROUP_NAME}",
        f"{FALLBACK_GROUP_NAME} = fallback,🇯🇵 NRT-全部,🇯🇵 NRT-AnyTLS,🇯🇵 NRT-Reality,🇺🇸 PHX-全部,{ALL_URL_TEST_GROUP_NAME},PROXY,url={URL_TEST_URL},interval=180,timeout=5",
        f"{ALL_URL_TEST_GROUP_NAME} = url-test,url={URL_TEST_URL},interval=300,tolerance=50,timeout=5,select=0,policy-regex-filter={ALL_NODES_REGEX}",
    ]
    for name, pattern in AGGREGATED_GROUPS:
        lines.append(
            f"{name} = url-test,url={URL_TEST_URL},"
            f"interval=300,tolerance=50,timeout=5,select=0,policy-regex-filter={pattern}"
        )
    return lines


def rule_policy(policy: str, include_proxy_groups: bool = True) -> str:
    return PROXY_GROUP_NAME if include_proxy_groups and policy == "PROXY" else policy


def load_routing():
    """Clash Verge order and policies, snapshotted by scripts/sync_clients.py."""
    routing = yaml.safe_load(ROUTING.read_text())
    providers = routing["providers"]
    rule_sets = routing["rule-sets"]
    policies = {item["name"]: item["policy"] for item in providers}
    policies["geoip-cn"] = routing["geoip-cn"]["policy"]
    policies["final"] = routing["final"]["policy"]
    if any(policy not in {"DIRECT", "PROXY", "REJECT"}
           for policy in [*policies.values(), *(item["policy"] for item in rule_sets)]):
        raise ValueError(f"Unsupported policy in {ROUTING}")
    if any(item["type"] not in {"RULE-SET", "DOMAIN-SET"} for item in rule_sets):
        raise ValueError(f"Unsupported rule set type in {ROUTING}")
    # Private-network lan moves first, so LAN DNS precedes the plaintext DNS
    # rejection; it does not overlap other providers.
    order = ["lan"] + [item["name"] for item in providers if item["name"] != "lan"]
    if len(order) != len(providers):
        raise ValueError(f"Duplicate or missing lan provider in {ROUTING}")
    return order, policies, rule_sets


def build(include_proxy_groups: bool = True, update_url: str = UPDATE_URL) -> str:
    policy = load_policy()
    order, policies, rule_sets = load_routing()
    actual = {path.stem for path in PROVIDERS.glob("*.yaml")}
    if actual != set(order):
        raise ValueError(f"Provider mismatch: missing={actual - set(order)}, extra={set(order) - actual}; "
                         "add the provider to Clash Verge and run scripts/sync_clients.py")
    lines = [
        "# Generated from jarvisluk/clash-rule-providers rules/classical/*.yaml and policy/routing.yaml.",
        "# Node subscription is configured separately in Shadowrocket.",
        "[General]",
        f"update-url = {update_url}",
        *shadowrocket_general(policy),
        "",
    ]
    if include_proxy_groups:
        lines.extend([*shadowrocket_proxy_groups(), ""])
    lines.append("[Rule]")
    for index, name in enumerate(order):
        if index == 1:
            # Known public DNS endpoints are hijacked above; reject any other
            # plaintext DNS that remains. Private LAN destinations precede this.
            lines.append("DST-PORT,53,REJECT")
        lines.append(f"# {name}")
        source = yaml.safe_load((PROVIDERS / f"{name}.yaml").read_text())
        payload = source.get("payload") if isinstance(source, dict) else None
        if not isinstance(payload, list):
            raise ValueError(f"Missing payload list in {name}")
        for raw in payload:
            if not isinstance(raw, str):
                raise ValueError(f"Invalid rule in {name}: {raw!r}")
            fields = [field.strip() for field in raw.split(",")]
            cidr = fields[0] in {"IP-CIDR", "IP-CIDR6"}
            valid_options = len(fields) == 2 or (
                cidr and len(fields) == 3 and fields[2] == "no-resolve"
            )
            if fields[0] not in SUPPORTED or not valid_options or not fields[1]:
                raise ValueError(f"Unsupported rule in {name}: {raw}")
            fields.insert(2, rule_policy(policies[name], include_proxy_groups))
            lines.append(",".join(fields))
    if rule_sets:
        lines.append("# third-party rule sets")
    lines.extend(
        f"{item['type']},{item['url']},{rule_policy(item['policy'], include_proxy_groups)}"
        for item in rule_sets
    )
    lines.extend([
        f"GEOIP,CN,{rule_policy(policies['geoip-cn'], include_proxy_groups)}",
        f"FINAL,{rule_policy(policies['final'], include_proxy_groups)}",
        "",
        *shadowrocket_hosts(policy),
        "",
    ])
    return "\n".join(lines)


def build_plain() -> str:
    return build(include_proxy_groups=False, update_url=PLAIN_UPDATE_URL)


if __name__ == "__main__":
    OUTPUT.parent.mkdir(exist_ok=True)
    OUTPUT.write_text(build())
    PLAIN_OUTPUT.write_text(build_plain())
    print(OUTPUT)
    print(PLAIN_OUTPUT)
