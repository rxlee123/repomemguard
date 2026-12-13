"""Regression checks for the metadata sent by tools/list."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from repomemguard.mcp_server import TOOLS, __version__


class ToolDocs(unittest.TestCase):
    def check_node(self, schema, value):
        self.assertTrue(schema["description"].strip())
        self.assertIn(value, schema["examples"])
        count = 1
        for key, child in schema.get("properties", {}).items():
            count += self.check_node(child, value[key])
        if "items" in schema:
            count += self.check_node(schema["items"], value[0])
        return count

    def test_tool_examples(self):
        self.assertEqual(__version__, "1.0.4")
        count = 0
        for tool in TOOLS:
            with self.subTest(tool=tool["name"]):
                self.assertTrue(tool["description"].strip())
                schema = tool["inputSchema"]
                args = schema["examples"][0]
                self.assertEqual(set(args), set(schema["properties"]))
                for key, field in schema["properties"].items():
                    count += self.check_node(field, args[key])
        self.assertEqual(count, 21)
