from textkit import slugify, word_count


def test_word_count_simple():
    assert word_count("the quick brown fox") == 4


def test_word_count_empty():
    assert word_count("   ") == 0


def test_slugify():
    assert slugify("Hello, World!") == "hello-world"
