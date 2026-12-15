"""질문이 대상을 이름 없이 가리키는지(설계 변경 27). "이 코드" · "아까 말한 방법" · 맨 변수("k를")처럼
지금 화면이나 방금 한 말을 가리키는 질문만 서비스가 지금 슬라이드를 찾아 근거 후보에 더한다.
글자 패턴만 본다(API 호출 없음). 넓게 잡아도 손해는 후보가 몇 개 늘어나는 것뿐이다(판정 모델이 그대로 거른다)."""
import re

_GENERIC = ("코드|루프|반복문|예제|예시|함수|부분|경우|방법|상황|문제|값|변수|식|수식|그림|표|그래프|"
            "슬라이드|화면|구조|프로그램|알고리즘|결과|명령|과정|단계|방식|줄|라인|개념|내용|설명")
_POINTING = re.compile(
    r"(?:^|[\s(\"'“‘])(?:이|그|저)\s?(?:" + _GENERIC + r")"   # 이 코드 · 그 예시 · 저 그래프
    r"|이러한|그러한|이런|그런|저런|이와 같은|방금|아까|위의|위에서|여기서|여기에|여기는|이거|그거|저거"
    r"|말한|말씀하신|보여\s?주신|보여\s?준"
)
# 소문자 한 글자만 변수로 본다("C는" · "R을"은 언어 이름일 수 있다).
_BARE_VARIABLE = re.compile(r"(?:^|[^A-Za-z0-9_.])[a-z](?:를|을|가|이|는|은|에|의|로|도|만)(?:\s|$|[?.,!])")


def points_without_name(question: str) -> bool:
    """질문이 가리키는 말(이 · 그 · 아까 · 방금 …)이나 맨 변수 한 글자로 대상을 말하면 True."""
    text = question.strip()
    return bool(_POINTING.search(text) or _BARE_VARIABLE.search(text))


# ---- 제목으로 가리키는 질문(설계 변경 28) -------------------------------------------------------
# "목차 설명해주세요" · "문제 정의 설명좀"처럼 내용 없이 슬라이드 제목으로 그 쪽을 가리키는 질문은
# 판정 모델 점수가 낮다.
# 서비스는 판정에서 낮은 점수로 이관될 때만 이 함수로 제목이 맞는 쪽을 찾아, 쪽 번호 질문처럼 그 쪽으로 답한다.

# 문장 끝 요청 말(긴 것부터 본다). 붙여 써도("목차설명해줘") 뗀다.
_REQUESTS = sorted((
    "설명해 주실 수 있나요", "설명해 주시겠어요", "설명해 주실래요", "설명해 주세요", "설명해주세요", "설명해 줄래요",
    "설명해줄래요", "설명해 줄래", "설명해줄래", "설명해 줘", "설명해줘", "설명해 봐", "설명해봐", "설명 좀 해 주세요",
    "설명 좀 해주세요", "설명 좀 해줘", "설명좀 해줘", "설명 좀", "설명좀", "설명 부탁해요", "설명 부탁드려요", "설명",
    "알려 주실래요", "알려 주세요", "알려주세요", "알려 줘", "알려줘", "알려 줄래", "알려줄래",
    "보여 주세요", "보여주세요",
    "보여 줘", "보여줘", "뭐예요", "뭐에요", "뭐야", "뭔가요", "뭔데", "뭐임", "무엇인가요", "무엇이에요", "무엇이야",
    "해 주세요", "해주세요", "해 줘", "해줘", "부탁해요", "부탁드려요",
), key=len, reverse=True)
# 요청 말 앞에 덧붙는 말. 하나씩 떼면서 매 단계를 후보로 남긴다("작업 순서 알려줘" → "작업 순서" · "작업").
_FILLERS = sorted(("순서", "내용", "부분", "슬라이드", "페이지", "에 대해서", "에 대해", "에대해서", "에대해",
                   "대해서", "대해", "좀", "한번", "한 번", "간단히", "자세히", "다시"), key=len, reverse=True)
# 제목 뒤에 붙을 수 있는 조사. 질문 쪽을 깎지 않고 "제목 + 조사"로 맞춘다
# ("정의"의 '의'를 조사로 지우지 않으려고).
_PARTICLES = ("", "을", "를", "이", "가", "은", "는", "에", "의", "와", "과", "도", "만",
              "이란", "란", "이라는", "라는")
_TRAILING = re.compile(r"[\s?？!！.。,~…·]+$")
# 제목 앞 번호: 구분자가 있을 때만("01 개요" · "1. 개요" · "1) 개요" · "제1장 개요" · "Part 1 개요" · "Ⅰ. 개요").
# "3D 프린팅" · "2024 트렌드"는 그대로 둔다.
_NUMBERING = re.compile(r"^\s*(?:\d{1,2}[.)](?!\d)\s*|\d{1,2}\s+|제\s*\d{1,2}\s*[장절부]\s*|"
                        r"part\s*\d{1,2}\s*[.:)\-]?\s*|"
                        r"[ⅰ-ⅻⅠ-Ⅻ]\s*[.)]?\s*)", re.IGNORECASE)
_NON_WORD = re.compile(r"[^\w]|_")

TITLE_LINES = 3          # 쪽 첫 조각의 앞 몇 줄을 제목 후보로 보나
TITLE_MAX_CHARS = 30     # 정규화 뒤 이보다 긴 줄은 제목으로 보지 않는다
TITLE_REPEAT_PAGES = 3   # 같은 줄 위치에 같은 글이 이만큼의 서로 다른 쪽에 있으면 머리글 · 꼬리글 · 구역 표시로 본다
TITLE_SPREAD_PAGES = 5   # 줄 위치와 상관없이 이만큼의 쪽 앞줄에 있어도 머리글로 본다


def _norm(text: str) -> str:
    return _NON_WORD.sub("", text.lower())


def request_cores(question: str) -> list:
    """질문에서 요청 말 · 덧붙는 말을 뒤에서부터 떼어 가며 남는 말의 정규화 후보들(2자 이상). 요청 말이 없으면 []."""
    text = _TRAILING.sub("", question.strip())
    for word in _REQUESTS:
        if text.endswith(word):
            text = _TRAILING.sub("", text[: -len(word)])
            break
    else:
        return []
    cores = []
    while True:
        core = _norm(text)
        if len(core) >= 2 and core not in cores:
            cores.append(core)
        for word in _FILLERS:
            if text.endswith(word) and len(text) > len(word):
                text = _TRAILING.sub("", text[: -len(word)])
                break
        else:
            return cores


def title_lines(first_chunk_text: str) -> list:
    """쪽 첫 조각 글의 앞 TITLE_LINES줄을 제목 후보로 정규화(번호 제거). 너무 짧거나 긴 줄은 None으로 자리만 남긴다."""
    lines = [line for line in (first_chunk_text or "").splitlines() if line.strip()][:TITLE_LINES]
    out = []
    for line in lines:
        norm = _norm(_NUMBERING.sub("", line, count=1))
        # 숫자만 있는 줄(쪽 번호 "10")은 제목이 아니다.
        out.append(norm if 2 <= len(norm) <= TITLE_MAX_CHARS and not norm.isdigit() else None)
    return out


def title_pages(question: str, pages: dict) -> list:
    """pages = {쪽 키: 그 쪽 첫 조각 글}. 질문이 그대로 가리키는 제목의 쪽 키들(pages 순서), 없으면 [].

    - 질문은 요청 말("설명해줘" · "알려줘" · "뭐야" …)로 끝나야 하고, 그것과 덧붙는 말("순서" · "내용" …)을 뗀 말이
      제목과 정확히 같아야 한다(제목 + 조사도 같다고 본다). 부분 일치는 보지 않는다.
    - 제목 후보는 쪽 첫 조각의 앞 3줄. 같은 줄 위치에 3쪽 이상, 또는 앞줄 어디든 5쪽 이상 있는 글은 머리글 등으로
      보고 뺀다(목차의 목록 줄은 위치가 달라, 두 쪽에 걸친 제목을 머리글로 잘못 보지 않는다).
    - 맞는 줄이 가장 앞에 있는 쪽들만 돌려준다(목차 쪽의 목록 줄보다 그 쪽의 첫 줄이 앞선다). 같은 제목이 두 쪽에
      걸치면 둘 다 돌려준다(그 쪽들을 함께 쓸지는 부르는 쪽이 정한다)."""
    cores = request_cores(question)
    if not cores:
        return []
    lines = {key: title_lines(text) for key, text in pages.items()}
    at, spread = {}, {}
    for norms in lines.values():
        for position, norm in set((i, n) for i, n in enumerate(norms) if n):
            at[(norm, position)] = at.get((norm, position), 0) + 1
        for norm in set(n for n in norms if n):
            spread[norm] = spread.get(norm, 0) + 1
    headers = {norm for (norm, _), count in at.items() if count >= TITLE_REPEAT_PAGES}
    headers |= {norm for norm, count in spread.items() if count >= TITLE_SPREAD_PAGES}
    wanted = set(cores)
    best, keys = None, []
    for key, norms in lines.items():
        for position, norm in enumerate(norms):
            if not norm or norm in headers:
                continue
            if any(core == norm + p for core in wanted for p in _PARTICLES):
                if best is None or position < best:
                    best, keys = position, [key]
                elif position == best:
                    keys.append(key)
                break
    return keys


def title_reference(question: str, pages: dict):
    """title_pages가 쪽 하나만 찾으면 그 키, 아니면 None(0.5.0과 같은 동작)."""
    keys = title_pages(question, pages)
    return keys[0] if len(keys) == 1 else None
