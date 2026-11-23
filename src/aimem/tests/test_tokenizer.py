import unittest

from aimem import tokenizer


class TokenizerTest(unittest.TestCase):
    def test_bigram_cjk(self):
        toks = tokenizer._bigram_tokens("我喜欢用Codex写代码")
        self.assertIn("喜欢", toks)
        self.assertIn("codex", [t.lower() for t in toks])

    def test_tokenize_cjk_two_char(self):
        self.assertTrue(tokenizer.tokenize("北京天气"))
        self.assertEqual(tokenizer.tokenize(""), "")

    def test_backend_name(self):
        self.assertIn(tokenizer.backend_name(), ("jieba", "bigram"))


if __name__ == "__main__":
    unittest.main()
