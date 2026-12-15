from retrieval.reference import points_without_name


def test_pointing_words_and_bare_variables_are_caught():
    for q in ("이 코드 왜 이래요?", "그 예시도 빨라요?", "이런 경우는 어떻게 해요", "아까 말한 방법이 뭐예요",
              "방금 그거 다시 설명해 주세요", "교수님이 말씀하신 부분이요", "k를 몇으로 바꾸면 돼요?",
              "y에 3을 넣으면요"):
        assert points_without_name(q), q


def test_named_questions_are_not_caught():
    for q in ("malloc이 뭐예요?", "목차 알려 주세요", "퀵 정렬의 시간 복잡도는?", "LLVM IR은 어떤 도구로 봐요",
              "힙에 잡은 메모리를 해제하지 않으면 어떻게 돼요", "p.12 내용 요약해 주세요", "이진 탐색은 언제 써요?",
              "O(n log n)이 무슨 뜻이에요", "C는 메모리를 어떻게 다뤄요?", "R을 쓰면 뭐가 좋아요"):
        assert not points_without_name(q), q
