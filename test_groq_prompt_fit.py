import ast
import re
import unittest
from pathlib import Path
from typing import Dict, List, Optional
from types import SimpleNamespace as NS

SRC = Path(__file__).with_name('app.py').read_text(encoding='utf-8')
ERR = ("Error code: 413 - {'error': {'message': 'Request too large for model `m` on tokens per minute "
       "(TPM): Limit 8000, Requested 9000, please reduce', 'code': 'rate_limit_exceeded'}}")
PROMPT = '指示\n# 【参考資料（出典）】\n' + '根' * 5000 + '末' * 1000 + '\n\n# 【外部検索結果】\n検索'


def load(create):
    nodes = [n for n in ast.parse(SRC).body
             if isinstance(n, ast.FunctionDef) and n.name in ('_fit_groq_prompt', '_groq_create_nonempty', 'call_groq')]
    ns = dict(re=re, Optional=Optional, List=List, Dict=Dict,
              logger=NS(info=print, warning=lambda *a: None),
              groq_client=NS(chat=NS(completions=NS(create=create))),
              groq_model_manager=NS(get_models_for_task=lambda t: ['a', 'b'], mark_limited=lambda *a: None))
    exec(compile(ast.Module(nodes, []), 'app', 'exec'), ns)
    return ns


class GroqPromptFit(unittest.TestCase):
    def test_retry_with_shorter_references(self):
        sent = []

        def create(**kw):
            sent.append(kw['messages'][0]['content'])
            if len(sent) == 1:
                raise Exception(ERR)
            return NS(choices=[NS(message=NS(content='OK'))])
        self.assertEqual(load(create)['call_groq'](PROMPT, 'q', []), 'OK')
        self.assertEqual(len(sent), 2)
        self.assertEqual(len(PROMPT) - len(sent[1]), 1948)
        self.assertTrue(sent[1].startswith('指示') and sent[1].endswith('# 【外部検索結果】\n検索'))
        self.assertNotIn('末', sent[1])

    def test_empty_body_retries_with_low_reasoning(self):
        sent = []

        def create(**kw):
            sent.append(kw.get('extra_body'))
            return NS(choices=[NS(message=NS(content='' if len(sent) == 1 else 'OK'))])
        self.assertEqual(load(create)['call_groq'](PROMPT, 'q', []), 'OK')
        self.assertEqual(sent, [None, {'reasoning_effort': 'low'}])

    def test_other_errors_do_not_cut(self):
        sent = []

        def create(**kw):
            sent.append(kw['messages'][0]['content'])
            raise Exception('429 Rate limit')
        self.assertIsNone(load(create)['call_groq'](PROMPT, 'q', []))
        self.assertEqual(sent, [PROMPT, PROMPT])


if __name__ == '__main__':
    unittest.main()
