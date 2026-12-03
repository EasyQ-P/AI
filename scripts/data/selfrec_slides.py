"""자체 녹음 강의(컴퓨터 네트워크 · 전송 계층) 한국어 교안 PDF 만들기 (12-02).

원본: MIT OCW 6.033 Spring 2018 Lecture 11 (Katrina LaCurts), CC BY-NC-SA 4.0. 흐름을 따라 한국어로 새로 씀.
녹음 강의 이름은 임시 SELF_NET_F26_L01(팀 확인 전). 글꼴은 Windows 맑은 고딕.

    uv run python scripts/data/selfrec_slides.py data/raw/selfrec-net
    → selfrec_net_L01_slides_ko.pdf · slides_source.json(쪽 글 원본)
"""
import json
import sys
from pathlib import Path

import pymupdf as fitz

FONT = "C:/Windows/Fonts/malgun.ttf"
FONT_B = "C:/Windows/Fonts/malgunbd.ttf"
CREDIT = "출처: MIT OCW 6.033 Spring 2018 Lecture 11 (Katrina LaCurts)을 바탕으로 한국어로 다시 씀 · CC BY-NC-SA 4.0"

SLIDES = [
    ("전송 계층: 신뢰성 있는 전송과 혼잡 제어", [
        "컴퓨터 네트워크 특강",
        "TCP는 어떻게 데이터를 빠짐없이, 순서대로, 그리고 네트워크를 막히게 하지 않으면서 보내는가",
        CREDIT,
    ]),
    ("오늘 다룰 내용", [
        "1. 인터넷은 무엇을 보장하지 않는가 (best-effort)",
        "2. 신뢰성 있는 전송: sequence number, ACK, 타임아웃",
        "3. Stop-and-Wait에서 Sliding Window로",
        "4. 창 크기 W는 얼마여야 하는가",
        "5. 혼잡 제어: 효율과 공정성, AIMD",
        "6. Slow Start, Fast Retransmit, Fast Recovery",
        "7. 정리와 남은 문제",
    ]),
    ("인터넷은 best-effort 네트워크", [
        "IP는 패킷을 '최선을 다해' 전달할 뿐 아무것도 보장하지 않는다",
        "패킷이 사라질 수 있다 (라우터 큐가 넘치면 버려짐)",
        "순서가 바뀔 수 있다 (서로 다른 경로로 가면 늦게 보낸 게 먼저 도착)",
        "중복될 수 있다 (재전송 때문에 같은 패킷이 두 번 도착)",
        "지연이 들쭉날쭉하다 (큐에서 기다리는 시간이 매번 다름)",
        "그래서 신뢰성은 양 끝(end host)의 전송 계층이 책임진다 → TCP",
    ]),
    ("신뢰성 있는 전송의 목표", [
        "목표: 보낸 모든 바이트가 정확히 한 번, 보낸 순서대로 상대 애플리케이션에 전달된다",
        "Sequence number: 패킷마다 번호를 붙인다 → 수신 측이 순서를 맞추고 중복을 버린다",
        "ACK(확인 응답): 수신 측이 '여기까지 받았다'고 알려 준다",
        "타임아웃: 일정 시간 안에 ACK가 안 오면 잃어버린 것으로 보고 다시 보낸다",
        "수신 측 버퍼: 순서가 어긋나 먼저 온 패킷은 잠시 보관했다가 순서대로 넘긴다",
    ]),
    ("가장 단순한 방법: Stop-and-Wait", [
        "패킷 하나를 보내고 그 ACK가 올 때까지 기다린 뒤 다음 패킷을 보낸다",
        "구현은 쉽지만 느리다: 한 RTT(왕복 시간)에 패킷 하나밖에 못 보낸다",
        "예: 패킷 1,500바이트, RTT 100 ms → 초당 15 KB, 약 120 kbps",
        "링크가 100 Mbps여도 0.1%만 쓰는 셈",
        "해결: ACK를 기다리지 않고 여러 패킷을 한꺼번에 보내 두자",
    ]),
    ("Sliding Window 프로토콜", [
        "송신 측은 ACK를 받지 못한 패킷을 최대 W개까지 동시에 보내 둘 수 있다 (W = 창 크기)",
        "가장 오래된 패킷의 ACK가 오면 창이 한 칸 밀리고, 새 패킷 하나를 보낸다",
        "처리량 ≈ W × 패킷 크기 / RTT",
        "앞의 예에서 W = 10이면 처리량도 10배",
        "W를 키울수록 빨라지지만, 무한정 키울 수는 없다 (뒤에서 다룸)",
    ]),
    ("ACK와 재전송", [
        "누적 ACK(cumulative ACK): 'k번까지 빠짐없이 받았다'는 뜻. 다음에 기대하는 번호를 알려 준다",
        "중간 패킷이 빠지면 수신 측은 같은 ACK를 계속 보낸다 → 중복 ACK(duplicate ACK)",
        "타임아웃 값(RTO)은 고정값이 아니라 측정한 RTT로 정한다",
        "RTO ≈ RTT 평균 + 4 × RTT 편차 (RTT가 들쭉날쭉할수록 넉넉하게)",
        "RTO가 너무 짧으면 멀쩡한 패킷을 또 보내고, 너무 길면 손실 복구가 늦어진다",
    ]),
    ("예시: W = 5에서 7번 패킷이 사라지면", [
        "송신 측은 1~11번을 차례로 보내고, 7번이 중간에 사라진다",
        "수신 측은 8, 9, 10, 11번을 받을 때마다 '6번까지 받았다'는 ACK를 다시 보낸다",
        "8~11번은 버리지 않고 버퍼에 보관한다",
        "7번의 타임아웃이 지나면 송신 측이 7번을 다시 보낸다",
        "7번이 도착하면 수신 측은 7~11번을 한꺼번에 넘기고 'ACK 11'을 보낸다",
    ]),
    ("창 크기 W는 얼마여야 할까", [
        "너무 작으면: 링크가 놀고 있다 (underutilization)",
        "너무 크면: 라우터 큐가 넘쳐 패킷이 버려진다 (congestion, 혼잡)",
        "기준: 대역폭-지연 곱(bandwidth-delay product) = 링크 속도 × RTT",
        "예: 10 Mbps × 100 ms = 1 Mbit = 125 KB ≈ 1,500바이트 패킷 83개",
        "문제: 송신 측은 링크 속도도, 다른 사용자가 몇 명인지도 모른다",
    ]),
    ("혼잡 제어가 어려운 이유", [
        "같은 병목 링크를 수많은 송신자가 함께 쓴다",
        "각 송신자의 수요는 계속 바뀐다 (영상, 다운로드, 웹 페이지 …)",
        "중앙에서 '너는 얼마만큼 보내라'고 정해 주는 주체가 없다",
        "송신자가 알 수 있는 건 자기 패킷이 손실됐는지, RTT가 얼마인지뿐",
        "그래서 TCP는 패킷 손실을 '혼잡하다'는 신호로 쓴다",
    ]),
    ("두 가지 목표: 효율과 공정성", [
        "병목 링크 용량을 B, 두 송신자의 전송 속도를 R1, R2라고 하자",
        "효율: R1 + R2 = B 일 때 링크를 꽉 채워 쓴다 (작으면 낭비, 크면 혼잡)",
        "공정성: R1 = R2 일 때 두 송신자가 똑같이 나눠 쓴다",
        "이상적인 지점: 두 선이 만나는 곳, R1 = R2 = B/2",
        "R1, R2를 가로 · 세로 축으로 놓은 그래프에서 이 점으로 가는 규칙을 찾는 문제",
    ]),
    ("AIMD: 덧셈 증가, 곱셈 감소", [
        "Additive Increase: 손실이 없으면 RTT마다 W를 1씩 늘린다",
        "Multiplicative Decrease: 손실이 생기면 W를 절반으로 줄인다",
        "덧셈 증가는 두 송신자의 차이를 그대로 두고, 곱셈 감소는 차이를 절반으로 줄인다",
        "그래서 반복할수록 공정선(R1 = R2) 쪽으로 다가가고, 결국 이상적인 지점 근처에서 오르내린다",
        "W 그래프는 톱니 모양이 된다 (천천히 오르고 뚝 떨어짐)",
    ]),
    ("Slow Start", [
        "W = 1에서 덧셈 증가만 하면 큰 창까지 가는 데 너무 오래 걸린다",
        "Slow Start: ACK 하나를 받을 때마다 W를 1씩 늘린다 → RTT마다 W가 2배",
        "이름과 달리 지수적으로 빠르게 늘어난다 ('시작 값이 작다'는 뜻의 slow)",
        "임계값(ssthresh)에 닿거나 손실이 나면 Slow Start를 멈추고 AIMD로 넘어간다",
        "연결을 처음 시작할 때와 타임아웃 뒤에 다시 쓴다",
    ]),
    ("Fast Retransmit과 Fast Recovery", [
        "패킷 하나만 사라진 경우, 타임아웃보다 중복 ACK가 먼저 온다",
        "Fast Retransmit: 같은 ACK가 3번 더 오면(dup ACK 3개) 타임아웃을 기다리지 않고 바로 재전송",
        "Fast Recovery: 이때는 W를 1로 떨어뜨리지 않고 절반으로만 줄여 AIMD를 이어 간다",
        "타임아웃이 나면 더 심각한 상황으로 보고 W = 1부터 Slow Start를 다시 한다",
    ]),
    ("TCP 창 크기의 변화 한눈에 보기", [
        "① 연결 시작: Slow Start로 W가 1, 2, 4, 8 … 로 빠르게 증가",
        "② 손실(dup ACK 3개): W를 절반으로 → 이후 RTT마다 1씩 증가 (톱니 모양)",
        "③ 다시 손실: 또 절반 → 다시 천천히 증가 … 반복",
        "④ 타임아웃: W = 1로 떨어지고 Slow Start부터 다시",
        "평소에는 ②~③의 톱니를 그리며 링크를 거의 꽉 채워 쓴다",
    ]),
    ("정리와 남은 문제", [
        "TCP = 신뢰성 있는 전송 + 혼잡 제어",
        "Sliding Window로 여러 패킷을 보내고, 누적 ACK · 타임아웃 · 중복 ACK로 손실을 복구한다",
        "AIMD로 창을 조절해 효율과 공정성을 함께 얻고, Slow Start와 Fast Retransmit/Recovery로 보완한다",
        "남은 문제: TCP는 큐가 가득 차서 패킷이 버려진 뒤에야 반응한다 → 지연이 커진다",
        "더 나은 방법은 없을까? → 다음 시간: 네트워크 안에서의 자원 관리 (RED, ECN 등)",
    ]),
]


def main() -> None:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    W, H = 960, 540
    for i, (title, bullets) in enumerate(SLIDES, 1):
        page = doc.new_page(width=W, height=H)
        page.insert_font(fontname="mg", fontfile=FONT)
        page.insert_font(fontname="mgb", fontfile=FONT_B)
        page.draw_rect(fitz.Rect(0, 0, W, 78), color=None, fill=(0.13, 0.27, 0.47))
        page.insert_textbox(fitz.Rect(40, 18, W - 40, 72), title, fontname="mgb", fontsize=26, color=(1, 1, 1))
        y = 105
        for b in bullets:
            small = b == CREDIT
            fs = 13 if small else 19
            numbered = b[:2].strip(".").isdigit() and b[1:3].startswith(". ")
            text = b if (small or i == 1 or numbered or b[:1] in "①②③④") else "• " + b
            rect = fitz.Rect(50, y, W - 50, H - 40)
            rc = page.insert_textbox(rect, text, fontname="mg", fontsize=fs, lineheight=1.35)
            used = (H - 40 - y) - rc
            y += used + (10 if not small else 6)
        page.insert_textbox(fitz.Rect(W - 120, H - 30, W - 20, H - 8), f"{i}", fontname="mg", fontsize=11,
                            align=fitz.TEXT_ALIGN_RIGHT, color=(0.4, 0.4, 0.4))
        if i > 1:
            page.insert_textbox(fitz.Rect(20, H - 30, W - 140, H - 8),
                                "컴퓨터 네트워크 · 전송 계층 | CC BY-NC-SA 4.0 (MIT OCW 6.033 L11 기반)",
                                fontname="mg", fontsize=9, color=(0.5, 0.5, 0.5))
    pdf = out / "selfrec_net_L01_slides_ko.pdf"
    doc.save(pdf)
    src = [{"page_no": i, "title": t, "bullets": b} for i, (t, b) in enumerate(SLIDES, 1)]
    (out / "slides_source.json").write_text(json.dumps(src, ensure_ascii=False, indent=1), encoding="utf-8")
    print(pdf, len(SLIDES))


if __name__ == "__main__":
    main()
