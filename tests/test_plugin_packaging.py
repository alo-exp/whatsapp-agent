"""Structural contract for dual Codex/Claude plugin packaging. Parses shipped manifests only: no host CLI, network, or real account data."""
import json, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parent.parent
SERVER="whatsapp-read"; PLUGIN="wand-whatsapp-agent"; ENTRY="whatsapp_read.py"; VERSION="0.2.0"
def load(rel): return json.loads((ROOT/rel).read_text(encoding="utf-8"))
def server_def(cfg,name=SERVER):
    s=cfg.get("mcpServers"); assert isinstance(s,dict) and name in s, "missing "+name; return s[name]
def assert_stdio(tc,srv,*,forced_read_only=False):
    tc.assertEqual(srv.get("command"),"python3"); tc.assertNotIn("url",srv)
    args=srv.get("args") or []
    if forced_read_only:
        tc.assertEqual(args[-1], "--read-only"); args=args[:-1]
    tc.assertEqual(args[:-1], ["-I", "-B"])
    tc.assertTrue(args[-1].endswith("/"+ENTRY) or args[-1] in (ENTRY,"./"+ENTRY), args)
    env=srv.get("env") or {}; inherited=srv.get("env_vars") or []; tc.assertTrue("WHATSAPP_AGENT_CONFIG" in env or "WHATSAPP_AGENT_CONFIG" in inherited, srv)
    v=str(env.get("WHATSAPP_AGENT_CONFIG","")); tc.assertTrue(("${WHATSAPP_AGENT_CONFIG" in v and not v.startswith("/")) or "WHATSAPP_AGENT_CONFIG" in inherited, srv)
class PluginPackagingTests(unittest.TestCase):
    def test_single_claude_registration_no_root_mcp_json(self):
        # Root .mcp.json is auto-discovered as a second project-scope whatsapp-read and duplicates the inline Claude registration.
        self.assertFalse((ROOT/".mcp.json").exists(), "root .mcp.json would duplicate the inline whatsapp-read registration")
        self.assertEqual(list(load(".claude-plugin/plugin.json")["mcpServers"]), [SERVER])
    def test_claude_plugin_manifest(self):
        m=load(".claude-plugin/plugin.json"); self.assertEqual(m["name"],PLUGIN); self.assertEqual(m["version"],VERSION)
        srv=m.get("mcpServers")
        srv=server_def(load(srv[2:] if srv.startswith("./") else srv)) if isinstance(srv,str) else server_def(m)
        assert_stdio(self,srv,forced_read_only=True); self.assertIn("${CLAUDE_PLUGIN_ROOT}"," ".join(srv["args"]))
    def test_codex_plugin_manifest(self):
        m=load(".codex-plugin/plugin.json"); self.assertEqual(m["name"],PLUGIN); self.assertEqual(m["version"],VERSION)
        ref=m["mcpServers"]; self.assertIsInstance(ref,str)
        srv=server_def(load(ref[2:] if ref.startswith("./") else ref)); assert_stdio(self,srv)
        self.assertIn(srv.get("cwd"),(".","./")); self.assertTrue(srv["args"][-1].startswith("./"))
    def test_local_marketplaces_point_at_this_checkout(self):
        e=load(".claude-plugin/marketplace.json")["plugins"][0]
        self.assertEqual((e["name"],e["source"],e["version"]),(PLUGIN,"./",VERSION))
        e=load(".agents/plugins/marketplace.json")["plugins"][0]
        self.assertEqual((e["name"],e["version"]),(PLUGIN,VERSION)); self.assertEqual(e["source"],{"source":"local","path":"./"})
    def test_no_write_or_network_surface(self):
        for rel in (".claude-plugin/plugin.json",".codex-plugin/plugin.json",".codex-plugin/mcp.json",".claude-plugin/marketplace.json",".agents/plugins/marketplace.json"):
            t=(ROOT/rel).read_text(encoding="utf-8").lower()
            for bad in ("sendmessage",chr(34)+"url"+chr(34),"http://","https://"):
                self.assertNotIn(bad,t,rel+" contains "+bad)
if __name__=="__main__": unittest.main()
