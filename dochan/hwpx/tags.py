"""확장 태그 이름({namespace}local)별 판정을 상한 안에서 재사용한다."""
from itertools import compress
from operator import attrgetter

MAX_CACHED_TAGS = 1024
MAX_CACHED_TAG_LENGTH = 256
tag_of = attrgetter('tag')


class TagCache(dict):
    """태그 → compute(tag). 조회는 cache[tag] 로 한다.

    XML 은 같은 태그 이름을 되풀이하므로 노드가 아니라 이름마다 한 번만 계산한다.
    악의적인 긴 이름은 담지 않고, 가득 차면 비워서 한 문서가 다음 문서까지 느리게 만들지 못하게 한다.
    """

    def __init__(self, compute):
        super().__init__()
        self._compute = compute

    def __missing__(self, tag):
        value = self._compute(tag)
        if isinstance(tag, str) and len(tag) <= MAX_CACHED_TAG_LENGTH:
            if len(self) >= MAX_CACHED_TAGS:
                self.clear()
            self[tag] = value
        return value

    def values_of(self, nodes):
        return map(self.__getitem__, map(tag_of, nodes))

    def matching(self, root):
        """값이 참인 노드만 문서 순서대로 낸다. 도는 동안 트리를 바꾸지 않아야 한다."""
        return compress(root.iter(), self.values_of(root.iter()))


def split_tag(tag):
    # 주석과 처리명령의 tag 는 문자열이 아니라 함수다.
    return tag.split('}', 1)[-1] if isinstance(tag, str) else ''


LOCAL_TAGS = TagCache(split_tag)
