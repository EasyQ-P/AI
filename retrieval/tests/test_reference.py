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


# ---- 설계 변경 28: 제목으로 가리키는 질문 ----
from retrieval.reference import request_cores, title_lines, title_pages, title_reference  # noqa: E402

DECK = {
    (1, 1): "EasyQ\n강연 중 질문에 AI가 답하는 서비스\n02 프로젝트 개발",
    (1, 2): "목차\n01 프로젝트 개요\n02 프로젝트 개발\n문제 정의\n시장 동향",
    (1, 3): "02 프로젝트 개발\n문제 정의\n강연 중 질문을 놓친다",
    (1, 4): "02 프로젝트 개발\n시장 동향\n실시간 Q&A 도구가 늘고 있다",
    (1, 5): "02 프로젝트 개발\nSlido\n실시간 질문 수집 도구",
}


def test_request_cores_strip_request_and_fillers():
    assert request_cores("목차 설명해주세요") == ["목차"]
    assert request_cores("목차 순서 설명좀") == ["목차순서", "목차"]
    assert request_cores("문제 정의 설명좀") == ["문제정의"]
    assert request_cores("목차설명해줘?") == ["목차"]
    assert request_cores("Slido가 뭐예요") == ["slido가"]
    assert request_cores("Slido와 차이가 뭐예요") == ["slido와차이가"]
    assert request_cores("목차") == []            # 요청 말이 없으면 보지 않는다
    assert request_cores("좀 설명해줘") == []      # 남는 말이 없다


def test_title_lines_numbering_kept_for_real_titles():
    assert title_lines("01 프로젝트 개요\n1. 문제 정의\n3D 프린팅") == ["프로젝트개요", "문제정의", "3d프린팅"]
    assert title_lines("2024 트렌드") == ["2024트렌드"]
    assert title_lines("10\n요약") == [None, "요약"]
    assert title_lines("6.172 강의") == ["6172강의"]
    assert title_lines("1.개요\n2) 방법") == ["개요", "방법"]
    assert title_lines("가\n" + "아주 긴 문장 " * 10) == [None, None]


def test_title_reference_picks_the_page_whose_first_line_is_the_title():
    assert title_reference("목차 설명해주세요", DECK) == (1, 2)
    assert title_reference("목차 알려줘", DECK) == (1, 2)
    assert title_reference("목차 순서 설명좀", DECK) == (1, 2)
    # 목차 쪽 4번째 줄의 "문제 정의"는 앞 3줄 밖이고, 3쪽에서는 머리글 다음 줄이다
    assert title_reference("문제 정의 설명좀", DECK) == (1, 3)
    assert title_reference("Slido가 뭐예요", DECK) == (1, 5)           # 제목 + 조사


def test_title_reference_no_partial_or_header_match():
    assert title_reference("Slido와 차이가 뭐예요", DECK) is None      # 부분 일치 없음
    assert title_reference("프로젝트 개발 설명해줘", DECK) is None     # 3쪽 이상 반복되는 구역 표시
    assert title_reference("목차", DECK) is None                       # 요청 말 없음
    assert title_reference("실시간 설명해줘", DECK) is None


def test_title_reference_tie_is_none():
    pages = {"a": "개요\n첫 덱", "b": "개요\n둘째 덱"}
    assert title_reference("개요 설명해줘", pages) is None
    assert title_reference("개요 설명해줘", {"a": "개요\n첫 덱", "b": "표지\n개요"}) == "a"


def test_title_reference_pdf_blocks_joined_by_newline():
    # PDF는 글 블록이 줄바꿈으로 이어진 첫 조각: 강의명 꼬리글이 반복되면 뺀다
    titles = ((1, "Cache Basics"), (2, "Loop Tiling"), (3, "Summary"))
    pdf = {p: f"6.172 Performance Engineering\n{t}\n본문 {p}" for p, t in titles}
    assert title_reference("Loop Tiling 설명해줘", pdf) == 2
    assert title_reference("6.172 Performance Engineering 설명해줘", pdf) is None


def test_title_pages_returns_every_page_of_a_title_that_continues():
    deck = {1: "목차\n문제 정의\n해결", 2: "문제 정의\n질문이 부담스럽다",
            3: "문제 정의\n수업을 놓친다", 4: "해결\n두 번 확인"}
    assert title_pages("문제 정의 설명해줘", deck) == [2, 3]
    assert title_reference("문제 정의 설명해줘", deck) is None       # 하나만 고르는 함수는 그대로
    assert title_pages("해결 설명해줘", deck) == [4]
    assert title_pages("실시간 설명해줘", deck) == []
    deck[5] = "문제 정의\n세 번째"
    assert title_pages("문제 정의 설명해줘", deck) == []               # 3쪽 이상: 머리글로 본다
