"""Focused negative controls: ratchet, qualified module resolution and cycles."""
import unittest
from check_rust import cyclic_edges, regressions, resolve


class Rules(unittest.TestCase):
    def setUp(self):
        self.modules = {
            ("a", ()): {}, ("a", ("x",)): {}, ("a", ("y",)): {},
            ("a", ("x", "nested")): {}, ("b", ()): {}, ("b", ("foo",)): {},
        }
        self.aliases = {"other": "b"}

    def target(self, path, scope=(), module=("x",)):
        return resolve(path.split("::"), scope, "a", module, self.modules, self.aliases)

    def test_paths(self):
        self.assertEqual(self.target("crate::y::Thing"), ("a", ("y",)))
        self.assertEqual(self.target("super::y::Thing"), ("a", ("y",)))
        self.assertEqual(self.target("self::nested::Thing"), ("a", ("x", "nested")))
        self.assertEqual(self.target("super::super::y::Thing", scope=("inline",)), ("a", ("y",)))
        self.assertEqual(self.target("other::foo::Thing"), ("b", ("foo",)))
        self.assertIsNone(self.target("Value::Null"))

    def test_exact_cycles(self):
        self.assertEqual(cyclic_edges({"a": {"b"}, "b": {"a", "c"}, "c": set()}), {("a", "b"), ("b", "a")})
        self.assertEqual(cyclic_edges({"a": {"b"}, "b": {"c"}, "c": {"a"}}), {("a", "b"), ("b", "c"), ("c", "a")})

    def test_debt_cannot_grow_or_return(self):
        self.assertEqual(regressions({"size:a": 601}, {"size:a": 700}), {})
        self.assertIn("size:a", regressions({"size:a": 701}, {"size:a": 700}))
        self.assertIn("size:a", regressions({"size:a": 601}, {}))
        self.assertIn("cycle:a->c", regressions({"cycle:a->c": 1}, {"cycle:a->b": 1}))


if __name__ == "__main__":
    unittest.main()
