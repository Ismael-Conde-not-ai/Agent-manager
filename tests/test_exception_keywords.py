"""Every AgentError subclass accepts code=/details=/retryable= on any Python.

On Python 3.11, ValueError and RuntimeError define their own __init__, so a
class like ValidationError(ValueError, AgentError) used to raise
"takes no keyword arguments" there (found by CI in Phase 7).
"""

import unittest

import integrations.argument_validator  # noqa: F401  (defines more subclasses)
from core.exceptions import AgentError


def all_subclasses(cls):
    for sub in cls.__subclasses__():
        yield sub
        yield from all_subclasses(sub)


class TestExceptionKeywords(unittest.TestCase):

    def test_every_subclass_accepts_the_keywords(self):
        subclasses = {
            cls for cls in all_subclasses(AgentError)
            if not cls.__module__.startswith("test_")
        }
        self.assertGreaterEqual(len(subclasses), 10)
        for cls in subclasses:
            with self.subTest(cls=cls.__name__):
                error = cls("msg", code="c", details={"a": 1}, retryable=True)
                self.assertEqual(
                    (str(error), error.code, error.details, error.retryable),
                    ("msg", "c", {"a": 1}, True),
                )

    def test_a_subclass_own_init_is_kept(self):
        class WithOwnInit(ValueError, AgentError):
            def __init__(self, source):
                AgentError.__init__(self, f"bad {source}", code="own")

        error = WithOwnInit("file.txt")
        self.assertEqual((str(error), error.code), ("bad file.txt", "own"))


if __name__ == "__main__":
    unittest.main()
