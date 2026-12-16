import copy
from pathlib import Path
import sys
import tempfile
import unittest

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from dns_policy import load_policy, mihomo_config, shadowrocket_general
from build_dns import outputs
from build_shadowrocket import PLAIN_UPDATE_URL, build, build_plain
from install_local_dns import attach_policy, merge_config


class DnsPolicyTests(unittest.TestCase):
    def test_default_uses_final_and_direct_uses_domestic_doh(self):
        config = mihomo_config(load_policy())
        dns = config["dns"]
        self.assertTrue(all(url.endswith("#Final") for url in dns["nameserver"]))
        self.assertEqual(dns["direct-nameserver"],
                         [url + "#DIRECT" for url in load_policy()["direct_resolvers"]])
        self.assertEqual(dns["fallback"], [])
        self.assertTrue(dns["direct-nameserver-follow-policy"])
        self.assertNotIn("proxy-groups", config)
        self.assertFalse(any("quickconnect" in item for item in dns["fake-ip-filter"]))

    def test_bootstrap_does_not_depend_on_the_tunnel(self):
        policy = load_policy()
        dns = mihomo_config(policy)["dns"]
        self.assertEqual(dns["proxy-server-nameserver"],
                         [url + "#DIRECT" for url in policy["direct_resolvers"]])
        general = "\n".join(shadowrocket_general(policy))
        self.assertIn("proxy-dns-server = https://223.5.5.5/dns-query#no-h3,223.5.5.5", general)
        self.assertIn("dns-direct-system = true", general)
        self.assertIn("dns-fallback-system = true", general)
        self.assertIn("always-ip-address = false", general)
        self.assertIn("ipv6 = false", general)

    def test_shadowrocket_uses_fast_direct_dns_and_system_bypass(self):
        policy = load_policy()
        general = dict(line.split(" = ", 1) for line in shadowrocket_general(policy)
                       if " = " in line)
        expected_direct = ",".join([*(f"{url}#no-h3" for url in policy["direct_resolvers"]),
                                    "223.5.5.5", "119.29.29.29"])
        self.assertEqual(general["dns-server"], expected_direct)
        self.assertEqual(general["direct-dns-server"], expected_direct)
        self.assertEqual(general["fallback-dns-server"], "system")
        self.assertEqual(general["bypass-system"], "true")
        self.assertIn("192.168.0.0/16", general["skip-proxy"])
        self.assertIn("192.168.0.0/16", general["tun-excluded-routes"])
        self.assertEqual(general["always-ip-address"], "false")
        self.assertEqual(general["ipv6"], "false")
        self.assertNotIn("hijack-dns", general)
        real = general["always-real-ip"].split(",")
        self.assertIn("ts.net", real)
        self.assertIn("*.ts.net", real)
        self.assertIn("*.lan", real)
        self.assertFalse(any(name.startswith("+.") for name in real))
        self.assertNotIn("DST-PORT,53,REJECT", build())

    def test_public_names_cannot_use_local_exception(self):
        policy = copy.deepcopy(load_policy())
        policy["local_resolvers"]["google.com"] = "system"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "policy.yaml"
            path.write_text(yaml.safe_dump(policy))
            with self.assertRaises(ValueError):
                load_policy(path)

    def test_plaintext_and_preselected_routes_are_rejected(self):
        for endpoint in ("8.8.8.8", "http://8.8.8.8/dns-query",
                         "https://8.8.8.8/dns-query#DIRECT"):
            policy = copy.deepcopy(load_policy())
            policy["public_resolvers"] = [endpoint]
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "policy.yaml"
                path.write_text(yaml.safe_dump(policy))
                with self.assertRaises(ValueError):
                    load_policy(path)

    def test_generated_artifacts_are_current(self):
        for path, expected in outputs().items():
            self.assertEqual(path.read_text(), expected, str(path))
        root = Path(__file__).resolve().parents[1]
        self.assertEqual((root / "shadowrocket/ruleproviders.conf").read_text(), build())
        self.assertEqual((root / "shadowrocket/ruleproviders-plain.conf").read_text(), build_plain())

    def test_install_preserves_routing_and_is_repeatable(self):
        from build_dns import override_script
        shared = mihomo_config(load_policy())
        script = 'function main(config) { config.rules = ["MATCH,DIRECT"]; return config; }\n'
        first = attach_policy(script, override_script(shared))
        self.assertEqual(first, attach_policy(first, override_script(shared)))
        verge = attach_policy(script, override_script(shared), app_owns_tun=True)
        self.assertIn("return applyPersonalDnsPolicy(config, true);", verge)
        self.assertEqual(verge, attach_policy(verge, override_script(shared), app_owns_tun=True))
        old = {"rules": ["MATCH,DIRECT"], "dns": {"fallback": ["system"]},
               "proxy-groups": [{"name": "Final", "type": "select", "proxies": ["DIRECT"]},
                                {"name": "DNS-Proxy", "type": "select", "proxies": ["DIRECT"]}],
               "tun": {"route-exclude-address": ["100.64.0.0/10"]}}
        merged = merge_config(old, shared)
        self.assertEqual(merged["rules"], ["MATCH,DIRECT"])
        self.assertEqual(merged["tun"]["route-exclude-address"], ["100.64.0.0/10"])
        self.assertEqual(merged["dns"]["fallback"], [])
        self.assertEqual([g["name"] for g in merged["proxy-groups"]], ["Final"])
        self.assertEqual(merge_config(merged, shared), merged)

    def test_verge_selection_decides_shadowrocket_policy(self):
        from sync_clients import resolve
        groups = {g["name"]: g for g in [
            {"name": "💿 Spotify", "type": "select", "proxies": ["DIRECT", "Tier"]},
            {"name": "Tier", "type": "select", "proxies": ["Auto", "DIRECT"]},
            {"name": "Auto", "type": "url-test", "proxies": []},
            {"name": "💀 Hijacking", "type": "select", "proxies": ["DIRECT", "REJECT"]},
        ]}
        self.assertEqual(resolve("💿 Spotify", groups, {}), "DIRECT")
        self.assertEqual(resolve("💿 Spotify", groups, {"💿 Spotify": "Tier"}), "PROXY")
        self.assertEqual(resolve("💿 Spotify", groups, {"💿 Spotify": "Tier", "Tier": "DIRECT"}), "DIRECT")
        self.assertEqual(resolve("💀 Hijacking", groups, {"💀 Hijacking": "REJECT"}), "REJECT")

    def test_clash_rule_sets_map_to_shadowrocket_lists(self):
        from sync_clients import BLACKMATRIX, shadowrocket_rule_set
        clash, rocket = BLACKMATRIX + "Clash/", BLACKMATRIX + "Shadowrocket/"
        self.assertEqual(shadowrocket_rule_set(clash + "ChinaMax/ChinaMax_Domain.yaml"),
                         ("DOMAIN-SET", rocket + "ChinaMax/ChinaMax_Domain.list"))
        self.assertEqual(shadowrocket_rule_set(clash + "ChinaMax/ChinaMax_IP.yaml"),
                         ("RULE-SET", rocket + "ChinaMax/ChinaMax.list"))
        self.assertEqual(shadowrocket_rule_set(clash + "Apple/Apple_Classical.yaml"),
                         ("RULE-SET", rocket + "Apple/Apple.list"))
        self.assertEqual(shadowrocket_rule_set(clash + "Game/GameDownload/GameDownload.yaml"),
                         ("RULE-SET", rocket + "Game/GameDownload/GameDownload.list"))
        self.assertIsNone(shadowrocket_rule_set(
            "https://raw.githubusercontent.com/MetaCubeX/meta-rules-dat/meta/geo/geosite/anthropic.mrs"))

    def test_shadowrocket_rule_sets_follow_personal_rules(self):
        from build_shadowrocket import EXCLUDED_SHADOWROCKET_RULE_SET_MARKERS, load_routing
        _, _, rule_sets = load_routing()
        expected_sets = [
            item for item in rule_sets
            if not any(marker in item["url"] for marker in EXCLUDED_SHADOWROCKET_RULE_SET_MARKERS)
        ]
        lines = build().splitlines()
        sets = [i for i, line in enumerate(lines) if line.startswith(("RULE-SET,", "DOMAIN-SET,"))]
        self.assertEqual(len(sets), len(expected_sets))
        self.assertEqual(sets, list(range(sets[0], sets[0] + len(sets))))
        self.assertTrue(lines[sets[-1] + 1].startswith("GEOIP,CN,"))
        self.assertTrue(lines[sets[0] - 2].startswith(("DOMAIN", "IP-CIDR")))
        self.assertFalse(any("ChinaMax" in line for line in lines))

    def test_shadowrocket_includes_core_proxy_groups(self):
        text = build()
        self.assertIn("[Proxy Group]", text)
        self.assertIn("🚀 节点选择 = select,♻️ 自动兜底,⚡ 全部测速,🇯🇵 NRT-全部,🇺🇸 PHX-全部,PROXY,", text)
        self.assertIn("♻️ 自动兜底 = fallback,🇯🇵 NRT-全部,🇺🇸 PHX-全部,⚡ 全部测速,PROXY,", text)
        self.assertIn("⚡ 全部测速 = url-test,", text)
        for group in ("🇯🇵 NRT-全部", "🇺🇸 PHX-全部"):
            self.assertIn(f"{group} = url-test,", text)
        for removed in ("🇯🇵 NRT-HY2", "🇯🇵 NRT-TUIC", "🇯🇵 NRT-AnyTLS", "🇯🇵 NRT-Reality",
                        "🇺🇸 PHX-HY2", "🇺🇸 PHX-TUIC", "🇺🇸 PHX-AnyTLS", "🇺🇸 PHX-Reality"):
            self.assertNotIn(removed, text)
        self.assertIn("FINAL,🚀 节点选择", text)

    def test_shadowrocket_plain_config_follows_selected_proxy(self):
        text = build_plain()
        self.assertIn(f"update-url = {PLAIN_UPDATE_URL}", text)
        self.assertNotIn("[Proxy Group]", text)
        self.assertIn("FINAL,PROXY", text)
        self.assertNotIn("DST-PORT,53,REJECT", text)


if __name__ == "__main__":
    unittest.main()
