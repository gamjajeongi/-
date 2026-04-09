import asyncio
import json
import logging
import os
import random
import re
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Deque, Dict, List, Optional, Set

import discord
from discord.ext import commands

# =========================
# 기본 설정
# =========================
# 필수 환경변수
# DISCORD_TOKEN=봇 토큰
# NETZACH_CHANNEL_NAMES=네짜흐-대화방,netzach-room
# DEFAULT_REPLY_CHANCE=0.14
# NETZACH_ROOM_REPLY_CHANCE=0.30
# SUMMARY_MESSAGE_LIMIT=120
# ALLOWED_GUILD_IDS=123456789012345678,987654321098765432   (선택)

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)

AFFINITY_FILE = DATA_DIR / "affinity.json"
RECENT_MESSAGES_FILE = DATA_DIR / "recent_messages.json"

TOKEN = os.getenv("DISCORD_TOKEN", "")
DEFAULT_REPLY_CHANCE = float(os.getenv("DEFAULT_REPLY_CHANCE", "0.14"))
NETZACH_ROOM_REPLY_CHANCE = float(os.getenv("NETZACH_ROOM_REPLY_CHANCE", "0.30"))
SUMMARY_MESSAGE_LIMIT = int(os.getenv("SUMMARY_MESSAGE_LIMIT", "120"))
NETZACH_CHANNEL_NAMES = {
    name.strip().lower()
    for name in os.getenv("NETZACH_CHANNEL_NAMES", "네짜흐-대화방").split(",")
    if name.strip()
}
ALLOWED_GUILD_IDS = {
    int(x.strip())
    for x in os.getenv("ALLOWED_GUILD_IDS", "").split(",")
    if x.strip().isdigit()
}

if not TOKEN:
    raise RuntimeError("DISCORD_TOKEN 환경변수가 비어 있습니다.")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("netzach_bot")

intents = discord.Intents.default()
intents.message_content = True
intents.guilds = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents, help_command=None)

# =========================
# 저장 유틸
# =========================
def load_json(path: Path, default):
    if not path.exists():
        return default
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        logger.warning("%s 로드 실패: %s", path.name, e)
        return default


def save_json(path: Path, data) -> None:
    temp = path.with_suffix(".tmp")
    with temp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    temp.replace(path)


affinity_data: Dict[str, Dict[str, int]] = load_json(AFFINITY_FILE, {})
recent_messages_store: Dict[str, List[dict]] = load_json(RECENT_MESSAGES_FILE, {})

# 메모리 캐시
recent_messages: Dict[int, Deque[dict]] = defaultdict(lambda: deque(maxlen=SUMMARY_MESSAGE_LIMIT))
for channel_id_str, messages in recent_messages_store.items():
    try:
        cid = int(channel_id_str)
    except ValueError:
        continue
    dq = deque(messages[-SUMMARY_MESSAGE_LIMIT:], maxlen=SUMMARY_MESSAGE_LIMIT)
    recent_messages[cid] = dq


# =========================
# 호감도
# =========================
DEFAULT_AFFINITY = 40
MAX_AFFINITY = 100
MIN_AFFINITY = 0

SPECIAL_STARTING_AFFINITY = {
    # 예시: "972012158265196625": 80,
}


def ensure_user_affinity(guild_id: int, user_id: int) -> int:
    guild_key = str(guild_id)
    user_key = str(user_id)
    if guild_key not in affinity_data:
        affinity_data[guild_key] = {}
    if user_key not in affinity_data[guild_key]:
        affinity_data[guild_key][user_key] = SPECIAL_STARTING_AFFINITY.get(user_key, DEFAULT_AFFINITY)
        save_json(AFFINITY_FILE, affinity_data)
    return affinity_data[guild_key][user_key]


def get_affinity(guild_id: int, user_id: int) -> int:
    return ensure_user_affinity(guild_id, user_id)


def set_affinity(guild_id: int, user_id: int, value: int) -> int:
    guild_key = str(guild_id)
    user_key = str(user_id)
    ensure_user_affinity(guild_id, user_id)
    affinity_data[guild_key][user_key] = max(MIN_AFFINITY, min(MAX_AFFINITY, value))
    save_json(AFFINITY_FILE, affinity_data)
    return affinity_data[guild_key][user_key]


def add_affinity(guild_id: int, user_id: int, delta: int) -> int:
    current = get_affinity(guild_id, user_id)
    return set_affinity(guild_id, user_id, current + delta)


def affinity_tier(score: int) -> str:
    if score >= 80:
        return "high"
    if score >= 50:
        return "mid"
    return "low"


# =========================
# 최근 메시지 저장 / 요약용
# =========================
def persist_recent_messages() -> None:
    serializable = {
        str(channel_id): list(dq)[-SUMMARY_MESSAGE_LIMIT:]
        for channel_id, dq in recent_messages.items()
    }
    save_json(RECENT_MESSAGES_FILE, serializable)


def remember_message(message: discord.Message) -> None:
    if not message.guild or message.author.bot:
        return
    content = message.content.strip()
    if not content:
        return

    item = {
        "author_id": message.author.id,
        "author_name": message.author.display_name,
        "content": content[:500],
        "created_at": message.created_at.replace(tzinfo=timezone.utc).isoformat(),
    }
    recent_messages[message.channel.id].append(item)

    # 너무 자주 디스크 기록하지 않도록 가볍게 확률 저장
    if random.random() < 0.08:
        persist_recent_messages()


# =========================
# 말투 / 대사
# =========================
HELP_TEXT = """```yaml
[네짜흐 기능]
!네짜흐도움      : 이 도움말 표시
!네짜흐          : 한마디 듣기
!위로            : 네짜흐식 위로
!칭찬            : 네짜흐식 칭찬
!맥주            : 맥주 관련 한마디
!오늘상태        : 오늘의 상태 확인
!오늘맥주력      : 오늘의 맥주력 확인
!호감도          : 현재 호감도 확인
!요약 [개수]      : 최근 채팅 요약 (기본 40, 최대 120)

[자동 기능]
- 대화 중 특정 키워드에 낮은 확률로 자동 반응
- 네짜흐 전용 채널에서는 반응 확률 증가
- 대사에 디코 닉네임 자동 반영
- 호감도에 따라 말투가 조금 달라짐
- 최근 채팅을 기억해서 요약 가능

[호감도]
- 기본 시작 호감도: 40
- 0~49   : 건조하고 거리감 있음
- 50~79  : 조금 부드러움
- 80~100 : 꽤 신뢰하는 말투
```"""

NEUTRAL_CALLS = [
    "...왜 부르죠, {user_name}.",
    "용건만 말해요, {user_name}.",
    "듣고는 있어요, {user_name}.",
    "...부른 건 당신이죠, {user_name}.",
    "괜히 일 얘기만 아니면 좋겠네요, {user_name}.",
]

COMFORT_LINES = {
    "low": [
        "...충분히 했잖아요, {user_name}. 더 망가지기 전에 쉬어요.",
        "버티는 게 꼭 좋은 건 아니에요, {user_name}.",
        "지금은 손 놓고 쉬는 편이 낫겠네요, {user_name}.",
        "억지로 괜찮은 척할 필요는 없어요, {user_name}.",
    ],
    "mid": [
        "...오늘은 여기까지 해도 될 것 같네요, {user_name}.",
        "충분히 버텼어요, {user_name}. 잠깐 쉬어요.",
        "너무 몰아붙이지는 마요, {user_name}. 오래 못 가요.",
        "괜찮아질 거예요. 적어도 지금보단요, {user_name}.",
    ],
    "high": [
        "...당신은 늘 너무 버텨요, {user_name}. 오늘은 좀 쉬어요.",
        "괜찮아요, {user_name}. 오늘 힘든 건 당신 잘못만은 아니니까.",
        "내버려 두면 안 될 정도로 지쳐 보이네요, {user_name}. 쉬어요.",
        "여기서는 다들 금방 닳아버리니까... 당신은 좀 덜 그랬으면 좋겠네요, {user_name}.",
    ],
}

PRAISE_LINES = {
    "low": [
        "...생각보다 괜찮았어요, {user_name}.",
        "그 정도면 됐죠, {user_name}.",
        "나쁘지 않았어요. 굳이 더 바랄 건 없고요, {user_name}.",
    ],
    "mid": [
        "...꽤 괜찮았어요, {user_name}. 굳이 티는 안 냈지만요.",
        "잘했네요, {user_name}. 그 정도면 충분해요.",
        "당신 치고가 아니라, 그냥 괜찮았어요, {user_name}.",
    ],
    "high": [
        "...잘했어요, {user_name}. 당신한테 맡기면 좀 덜 귀찮아져서 좋네요.",
        "역시 당신이네요, {user_name}. 믿고 맡길 만했어요.",
        "생각보다가 아니라, 정말 잘했어요, {user_name}.",
    ],
}

BEER_LINES = [
    "...맥주 얘기면 조금 더 들을 생각은 있어요, {user_name}.",
    "일 얘기보다 훨씬 낫네요. 맥주면 더 좋고요, {user_name}.",
    "이럴 때 캔맥주 하나 있으면 좀 나았을 텐데요, {user_name}.",
    "맥주 자판기라도 하나 들여놓으면 덜 피곤할 것 같네요, {user_name}.",
    "...역시 맥주 얘기가 제일 현실적이네요, {user_name}.",
]

STATUS_LINES = [
    "오늘 상태는... 그럭저럭 버틸 만은 하겠네요, {user_name}.",
    "오늘은 말 수를 줄이는 편이 좋겠네요, {user_name}. 피곤해 보여요.",
    "상태가 썩 좋아 보이진 않네요, {user_name}. 무리는 하지 마요.",
    "오늘은 이상하게도 평소보다 괜찮아 보이네요, {user_name}.",
    "...오늘은 그냥 조용히 넘어가면 좋겠네요, {user_name}.",
]

HIGH_AFFINITY_BONUS = [
    "...왔네요, {user_name}. 당신이 오면 조금 덜 귀찮긴 해요.",
    "당신이면 대충 설명해도 알아듣겠죠, {user_name}.",
    "또 왔군요, {user_name}. 나쁘진 않네요.",
    "...당신은 그래도 덜 피곤하게 하는 편이에요, {user_name}.",
]

LOW_AFFINITY_BONUS = [
    "...용건 없으면 조용히 쉬는 게 낫지 않나요, {user_name}.",
    "일만 늘리지 않으면 좋겠네요, {user_name}.",
    "지금은 굳이 말 걸지 않아도 됐을 텐데요, {user_name}.",
]


def pick_affinity_line(bucket: Dict[str, List[str]], score: int, user_name: str) -> str:
    tier = affinity_tier(score)
    return random.choice(bucket[tier]).format(user_name=user_name)


# =========================
# 키워드 카테고리
# 150개 이상 키워드를 category로 묶어서 관리
# =========================
CATEGORY_REPLIES = {
    "greeting": [
        "...왔네요, {user_name}.",
        "또 보네요, {user_name}.",
        "굳이 인사까지. 성실하네요, {user_name}.",
    ],
    "call": [
        "...들었어요, {user_name}. 용건만 말해요.",
        "부른 건 당신이죠, {user_name}.",
        "네, {user_name}. 아직은 듣고 있어요.",
    ],
    "tired": [
        "...쉬어요, {user_name}. 쓰러지면 더 귀찮아져요.",
        "버티지 말고 잠깐 멈춰요, {user_name}.",
        "지금 상태로 오래 가긴 힘들겠네요, {user_name}.",
    ],
    "sleep": [
        "...자요, {user_name}. 지금 자는 게 제일 효율적이에요.",
        "버티다가 망가지느니 자는 게 낫죠, {user_name}.",
        "늦기 전에 자요, {user_name}.",
    ],
    "lazy": [
        "...그럼 하지 마요, {user_name}. 꼭 해야 하는 일만 하고.",
        "저도 그래요. 그래서 최소한만 합니다, {user_name}.",
        "굳이 해야 하나 싶죠, {user_name}.",
    ],
    "hard": [
        "...그만둬도 돼요, {user_name}. 다 버티다 닳아 없어지니까.",
        "충분히 했잖아요, {user_name}. 더 할 필요 있나요.",
        "그 상태로 계속 가면 망가져요, {user_name}.",
    ],
    "stress": [
        "...그럴 가치 있나요, {user_name}.",
        "시간 아깝네요. 그냥 흘려보내요, {user_name}.",
        "붙잡을수록 더 피곤해져요, {user_name}.",
    ],
    "sad": [
        "...그럴 때도 있죠, {user_name}.",
        "억지로 괜찮은 척 안 해도 돼요, {user_name}.",
        "시간 지나면 조금은 흐려질 거예요, {user_name}.",
    ],
    "angry": [
        "...화낼 가치가 있나 싶네요, {user_name}.",
        "지금은 조금 식히는 게 낫겠어요, {user_name}.",
        "그 감정 오래 들고 있으면 더 피곤해져요, {user_name}.",
    ],
    "study": [
        "...해야 하긴 하죠, {user_name}.",
        "근데 지금이 꼭 그 타이밍인지는 모르겠네요, {user_name}.",
        "조금 미뤄도 큰 차이는 없을 것 같은데요, {user_name}.",
    ],
    "exam": [
        "...시험은 결국 끝나요, {user_name}. 그 점은 마음에 드네요.",
        "긴장해도 결과가 크게 달라지진 않을 텐데요, {user_name}.",
        "망해도 세상이 끝나진 않아요, {user_name}.",
    ],
    "assignment": [
        "...또 미뤄둔 거죠, {user_name}.",
        "안 하면 더 귀찮아지겠네요, {user_name}.",
        "지금 하기엔 늦은 감이 있지만... 해야겠죠, {user_name}.",
    ],
    "school": [
        "...가기 싫겠네요, {user_name}.",
        "그래도 가긴 가야겠죠, {user_name}.",
        "이미 피곤한 하루 같네요, {user_name}.",
    ],
    "game": [
        "...또 시작이네요, {user_name}. 결과는 뻔할 텐데.",
        "적당히 해요, {user_name}. 과하면 더 귀찮아져요.",
        "승부보다 멘탈이 먼저 무너질 것 같네요, {user_name}.",
    ],
    "win": [
        "...운이 좋았네요, {user_name}.",
        "생각보다 괜찮은 결과네요, {user_name}.",
        "굳이 크게 티 내진 않겠지만... 잘했어요, {user_name}.",
    ],
    "lose": [
        "...예상대로네요, {user_name}.",
        "그럴 수도 있죠. 다음에 덜 지면 되고요, {user_name}.",
        "별일 아니에요. 다들 한 번쯤은 망해요, {user_name}.",
    ],
    "food": [
        "...먹어요, {user_name}. 안 먹으면 더 예민해질 뿐이니까.",
        "참을 이유는 없어 보이네요, {user_name}.",
        "먹는 건 미루지 않는 편이 낫죠, {user_name}.",
    ],
    "latefood": [
        "...먹고 후회하겠지만, 그래도 먹을 거잖아요, {user_name}.",
        "나쁘진 않네요. 저도 맥주 한잔 생각나는 시간이에요, {user_name}.",
        "야식은 늘 귀찮은 후회를 남기죠, {user_name}.",
    ],
    "beer": [
        "...맥주면 조금 더 진지하게 들을 수 있어요, {user_name}.",
        "그거 좋네요. 일보다 훨씬 나아요, {user_name}.",
        "드디어 제대로 된 주제가 나왔네요, {user_name}.",
    ],
    "thanks": [
        "...굳이요, {user_name}.",
        "별거 아닌데요, {user_name}.",
        "신경 쓰지 마요, {user_name}.",
    ],
    "sorry": [
        "...됐어요, {user_name}.",
        "굳이 사과까지는, {user_name}.",
        "이미 지나간 일 아닌가요, {user_name}.",
    ],
    "love": [
        "...피곤해질 텐데요, {user_name}.",
        "그래도 뭐, 알아서 하세요, {user_name}.",
        "그런 걸 믿는 타입이었나요, {user_name}.",
    ],
    "lonely": [
        "...익숙해지면 조금 편해지긴 해요, {user_name}.",
        "굳이 억지로 채우려 애쓰진 말아요, {user_name}.",
        "혼자인 것도 나쁘진 않죠, {user_name}.",
    ],
    "money": [
        "...돈 얘기는 언제 들어도 반갑진 않네요, {user_name}.",
        "있어도 문제고, 없어도 더 문제죠, {user_name}.",
        "결국 또 돈이군요, {user_name}.",
    ],
    "work": [
        "...일 얘기라면 벌써 피곤하네요, {user_name}.",
        "꼭 해야 한다면 최소한으로 끝내요, {user_name}.",
        "일은 늘 귀찮고, 끝나도 또 오죠, {user_name}.",
    ],
    "discord": [
        "...여기 계속 있을 건가요, {user_name}.",
        "시간 녹는 소리가 들리네요, {user_name}.",
        "그래도 이쪽이 현실보단 덜 피곤하겠네요, {user_name}.",
    ],
    "fun": [
        "...그 정도면 나쁘진 않네요, {user_name}.",
        "조금 웃기긴 하네요. 아주 조금, {user_name}.",
        "기대보단 낫네요, {user_name}.",
    ],
    "ruina": [
        "...도서관치곤 시끄럽네요, {user_name}.",
        "지정사서들이 일하는 동안, 당신은 너무 떠들지 말아요, {user_name}.",
        "도서관 분위기는 좋지만, 일은 여전히 귀찮네요, {user_name}.",
    ],
    "meme": [
        "...그렇게까지 놀랄 일인지는 모르겠네요, {user_name}.",
        "대단한 일처럼 말하지만, 결국 또 그런 류겠죠, {user_name}.",
        "좀 과장된 것 같지만... 뭐, 넘어가죠, {user_name}.",
    ],
}

KEYWORD_TO_CATEGORY = {
    # 1~15 인사/호출
    "안녕": "greeting", "하이": "greeting", "ㅎㅇ": "greeting", "왔어": "greeting", "왔다": "greeting",
    "굿모닝": "greeting", "잘자": "greeting", "굿나잇": "greeting", "복귀": "greeting", "출근": "greeting",
    "다녀옴": "greeting", "다녀왔": "greeting", "네짜흐": "call", "불러": "call", "호출": "call",

    # 16~30 피로/수면
    "피곤": "tired", "지침": "tired", "녹초": "tired", "피폐": "tired", "무기력": "tired",
    "컨디션": "tired", "아픔": "tired", "두통": "tired", "어지러": "tired", "졸려": "sleep",
    "잠와": "sleep", "자고싶": "sleep", "눕고싶": "sleep", "잠": "sleep", "취침": "sleep",

    # 31~40 귀찮/힘듦
    "귀찮": "lazy", "귀차나": "lazy", "하기싫": "lazy", "일하기싫": "lazy", "힘들": "hard",
    "버겁": "hard", "빡세": "hard", "죽겠": "hard", "한계": "hard", "무리": "hard",

    # 41~50 감정
    "스트레스": "stress", "짜증": "stress", "답답": "stress", "불안": "stress", "현타": "stress",
    "우울": "sad", "슬퍼": "sad", "눈물": "sad", "울고싶": "sad", "속상": "sad",

    # 51~58 화남
    "화나": "angry", "빡침": "angry", "열받": "angry", "화남": "angry", "개빡": "angry",
    "화난다": "angry", "짜증나": "angry", "분노": "angry",

    # 59~70 공부/시험/학교
    "공부": "study", "시험": "exam", "중간": "exam", "기말": "exam", "퀴즈": "exam",
    "과제": "assignment", "레포트": "assignment", "발표": "assignment", "수행": "assignment", "학교": "school",
    "수업": "school", "교수": "school",

    # 71~80 학교 기타
    "선생": "school", "지각": "school", "출석": "school", "결석": "school", "학점": "school",
    "과락": "school", "조별": "assignment", "조별과제": "assignment", "발표망": "assignment", "숙제": "assignment",

    # 81~100 게임/승패
    "게임": "game", "롤": "game", "발로": "game", "오버워치": "game", "로아": "game",
    "피파": "game", "원신": "game", "메이플": "game", "스타": "game", "마크": "game",
    "몬헌": "game", "매칭": "game", "큐": "game", "랭크": "game", "일반겜": "game",
    "캐리": "win", "이김": "win", "승리": "win", "클리어": "win", "연승": "win",

    # 101~110 패배
    "짐": "lose", "패배": "lose", "연패": "lose", "트롤": "lose", "던짐": "lose",
    "망함": "lose", "망했다": "lose", "졌다": "lose", "패배함": "lose", "실패": "lose",

    # 111~125 음식
    "배고파": "food", "밥": "food", "아침": "food", "점심": "food", "저녁": "food",
    "치킨": "food", "피자": "food", "햄버거": "food", "라면": "food", "배불러": "food",
    "카레": "food", "국밥": "food", "돈까스": "food", "떡볶이": "food", "커피": "food",

    # 126~135 야식/맥주
    "야식": "latefood", "새벽": "latefood", "먹을까": "latefood", "술": "beer", "맥주": "beer",
    "한잔": "beer", "캔맥": "beer", "해장": "beer", "소주": "beer", "안주": "beer",

    # 136~145 감사/사과/연애
    "고마워": "thanks", "감사": "thanks", "땡큐": "thanks", "미안": "sorry", "사과": "sorry",
    "사랑": "love", "연애": "love", "고백": "love", "썸": "love", "이별": "love",

    # 146~155 외로움/친구/돈
    "외로워": "lonely", "혼자": "lonely", "친구": "lonely", "심심": "lonely", "쓸쓸": "lonely",
    "돈": "money", "월급": "money", "알바": "money", "돈없어": "money", "거지": "money",

    # 156~165 일/디코
    "일": "work", "업무": "work", "노동": "work", "직장": "work", "회사": "work",
    "디코": "discord", "디스코드": "discord", "서버": "discord", "채팅": "discord", "통화": "discord",

    # 166~175 웃김/밈/라오루
    "웃김": "fun", "재밌": "fun", "노잼": "fun", "ㅋㅋ": "meme", "ㅎㅎ": "meme",
    "ㄹㅇ": "meme", "실화": "meme", "레전드": "meme", "에바": "meme", "대박": "meme",
    "라오루": "ruina", "도서관": "ruina", "지정사서": "ruina", "일반사서": "ruina", "접대": "ruina",
}

assert len(KEYWORD_TO_CATEGORY) >= 150


# =========================
# 요약 기능
# - 외부 AI 없이 동작하는 규칙 기반 요약
# =========================
STOPWORDS = {
    "그리고", "그러면", "근데", "그냥", "진짜", "약간", "너무", "이거", "저거", "그거",
    "오늘", "내일", "어제", "지금", "방금", "나는", "너는", "우리는", "이건", "저는",
    "하다", "했어", "해요", "하는", "있다", "없다", "그런", "이런", "저런", "ㅋㅋ", "ㅎㅎ",
    "ㄹㅇ", "진심", "뭔가", "일단", "아니", "응", "음", "네", "그래", "뭐", "좀",
}


def tokenize_korean(text: str) -> List[str]:
    words = re.findall(r"[가-힣A-Za-z0-9]{2,}", text.lower())
    return [w for w in words if w not in STOPWORDS]


@dataclass
class SummaryResult:
    total_messages: int
    participants: List[str]
    top_keywords: List[str]
    bullet_points: List[str]



def build_summary(channel_id: int, limit: int) -> Optional[SummaryResult]:
    msgs = list(recent_messages.get(channel_id, []))[-limit:]
    if not msgs:
        return None

    participants_counter = Counter(m["author_name"] for m in msgs)
    participants = [name for name, _ in participants_counter.most_common(5)]

    all_tokens: List[str] = []
    for m in msgs:
        all_tokens.extend(tokenize_korean(m["content"]))
    top_keywords = [w for w, _ in Counter(all_tokens).most_common(6)]

    # 메시지 점수화: 길이 + 키워드 포함 수
    scored = []
    for m in msgs:
        score = 0
        tokens = tokenize_korean(m["content"])
        score += min(len(tokens), 8)
        score += sum(1 for t in tokens if t in top_keywords)
        # 명령어는 제외 우선
        if m["content"].startswith("!"):
            score -= 3
        # 너무 짧은 반응 제외
        if len(m["content"]) < 4:
            score -= 2
        scored.append((score, m))

    picked = []
    used_authors = Counter()
    for _, m in sorted(scored, key=lambda x: x[0], reverse=True):
        if len(picked) >= 4:
            break
        if used_authors[m["author_name"]] >= 2:
            continue
        content = m["content"].strip()
        if content.startswith("!"):
            continue
        used_authors[m["author_name"]] += 1
        picked.append(f"- **{m['author_name']}**: {content[:120]}")

    if not picked:
        picked.append("- 최근 대화는 짧은 반응 위주라 핵심 내용을 뽑기 어려웠어요.")

    return SummaryResult(
        total_messages=len(msgs),
        participants=participants,
        top_keywords=top_keywords,
        bullet_points=picked,
    )


# =========================
# 보조 함수
# =========================
def clamp_probability(p: float) -> float:
    return max(0.0, min(1.0, p))


def get_reply_probability(channel: discord.abc.GuildChannel) -> float:
    base = DEFAULT_REPLY_CHANCE
    if hasattr(channel, "name") and channel.name.lower() in NETZACH_CHANNEL_NAMES:
        return clamp_probability(NETZACH_ROOM_REPLY_CHANCE)
    return clamp_probability(base)


def allowed_guild(guild: Optional[discord.Guild]) -> bool:
    if guild is None:
        return False
    if not ALLOWED_GUILD_IDS:
        return True
    return guild.id in ALLOWED_GUILD_IDS


def format_random(lines: List[str], user_name: str) -> str:
    return random.choice(lines).format(user_name=user_name)


def find_triggered_category(content: str) -> Optional[str]:
    lowered = content.lower()
    for keyword, category in KEYWORD_TO_CATEGORY.items():
        if keyword.lower() in lowered:
            return category
    return None


# =========================
# 이벤트
# =========================
@bot.event
async def on_ready():
    logger.info("%s 준비 완료", bot.user)
    persist_recent_messages()
    try:
        await bot.change_presence(
            activity=discord.Game(name="도서관에서 대충 버티는 중")
        )
    except Exception as e:
        logger.warning("상태 메시지 설정 실패: %s", e)


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return
    if not allowed_guild(message.guild):
        return

    remember_message(message)
    ensure_user_affinity(message.guild.id, message.author.id)

    # 명령어 먼저 처리하되, 자동반응도 함께 살리기 위해 process_commands는 마지막에 호출
    content = message.content.strip()
    triggered_category = find_triggered_category(content)

    should_consider_reply = (
        triggered_category is not None
        and not content.startswith(bot.command_prefix)
    )

    if should_consider_reply:
        chance = get_reply_probability(message.channel)
        if random.random() < chance:
            score = get_affinity(message.guild.id, message.author.id)
            user_name = message.author.display_name
            lines = CATEGORY_REPLIES[triggered_category]
            reply = format_random(lines, user_name)

            # 가끔 호감도 보정 대사 추가
            if random.random() < 0.12:
                if score >= 80:
                    reply = random.choice(HIGH_AFFINITY_BONUS).format(user_name=user_name)
                elif score < 30:
                    reply = random.choice(LOW_AFFINITY_BONUS).format(user_name=user_name)

            try:
                await message.channel.send(reply, allowed_mentions=discord.AllowedMentions.none())
            except Exception as e:
                logger.warning("자동 반응 실패: %s", e)

            # 약한 호감도 증감
            positive_categories = {"thanks", "beer", "win", "greeting", "call"}
            negative_categories = {"angry", "stress", "lose"}
            if triggered_category in positive_categories:
                add_affinity(message.guild.id, message.author.id, 1)
            elif triggered_category in negative_categories and random.random() < 0.30:
                add_affinity(message.guild.id, message.author.id, -1)

    await bot.process_commands(message)


# =========================
# 명령어
# =========================
@bot.command(name="네짜흐도움")
async def netzach_help(ctx: commands.Context):
    await ctx.send(HELP_TEXT)


@bot.command(name="네짜흐")
async def netzach_call(ctx: commands.Context):
    score = get_affinity(ctx.guild.id, ctx.author.id)
    user_name = ctx.author.display_name

    pool = list(NEUTRAL_CALLS)
    if score >= 80:
        pool += HIGH_AFFINITY_BONUS
    elif score < 30:
        pool += LOW_AFFINITY_BONUS

    await ctx.send(format_random(pool, user_name), allowed_mentions=discord.AllowedMentions.none())
    add_affinity(ctx.guild.id, ctx.author.id, 1)


@bot.command(name="위로")
async def comfort(ctx: commands.Context):
    score = get_affinity(ctx.guild.id, ctx.author.id)
    await ctx.send(
        pick_affinity_line(COMFORT_LINES, score, ctx.author.display_name),
        allowed_mentions=discord.AllowedMentions.none(),
    )
    add_affinity(ctx.guild.id, ctx.author.id, 2)


@bot.command(name="칭찬")
async def praise(ctx: commands.Context):
    score = get_affinity(ctx.guild.id, ctx.author.id)
    await ctx.send(
        pick_affinity_line(PRAISE_LINES, score, ctx.author.display_name),
        allowed_mentions=discord.AllowedMentions.none(),
    )
    add_affinity(ctx.guild.id, ctx.author.id, 2)


@bot.command(name="맥주")
async def beer(ctx: commands.Context):
    await ctx.send(
        format_random(BEER_LINES, ctx.author.display_name),
        allowed_mentions=discord.AllowedMentions.none(),
    )
    add_affinity(ctx.guild.id, ctx.author.id, 1)


@bot.command(name="오늘상태")
async def today_status(ctx: commands.Context):
    await ctx.send(
        format_random(STATUS_LINES, ctx.author.display_name),
        allowed_mentions=discord.AllowedMentions.none(),
    )


@bot.command(name="오늘맥주력")
async def today_beer_power(ctx: commands.Context):
    score = random.randint(0, 100)
    if score >= 80:
        comment = "...꽤 높은 편이네요. 일보다 맥주가 우선인 날 같아요."
    elif score >= 50:
        comment = "그럭저럭이네요. 한 캔 정도면 충분할지도 모르겠어요."
    else:
        comment = "낮네요. 오늘은 맥주보다 수면이 먼저일 것 같아요."

        await ctx.send(
    f"{ctx.author.display_name}, 오늘의 맥주력은 **{score}점**.\n{comment}",
    allowed_mentions=discord.AllowedMentions.none(),
)


@bot.command(name="호감도")
async def affinity(ctx: commands.Context):
    score = get_affinity(ctx.guild.id, ctx.author.id)
    tier = affinity_tier(score)
    tier_text = {"low": "건조함", "mid": "무난함", "high": "신뢰"}[tier]
    await ctx.send(f"{ctx.author.display_name}, 현재 호감도는 **{score} / 100**. 상태는 **{tier_text}** 단계예요.")


@bot.command(name="호감도조정")
@commands.has_permissions(administrator=True)
async def adjust_affinity(ctx: commands.Context, member: discord.Member, amount: int):
    new_value = add_affinity(ctx.guild.id, member.id, amount)
    await ctx.send(f"{member.display_name}의 호감도를 조정했어요. 현재 값: **{new_value}**")


@adjust_affinity.error
async def adjust_affinity_error(ctx: commands.Context, error):
    if isinstance(error, commands.MissingPermissions):
        await ctx.send("관리자만 사용할 수 있어요.")
    else:
        await ctx.send("형식: `!호감도조정 @유저 숫자`")


@bot.command(name="요약")
async def summarize_chat(ctx: commands.Context, count: Optional[int] = 40):
    count = max(10, min(SUMMARY_MESSAGE_LIMIT, count or 40))
    result = build_summary(ctx.channel.id, count)
    if result is None:
        await ctx.send("요약할 최근 채팅이 없네요.")
        return

    participants_text = ", ".join(result.participants) if result.participants else "없음"
    keywords_text = ", ".join(result.top_keywords) if result.top_keywords else "딱히 없음"
    bullets = "\n".join(result.bullet_points)

    text = (
        f"**최근 채팅 요약**\n"
        f"- 기준 메시지 수: {result.total_messages}\n"
        f"- 자주 보인 사람: {participants_text}\n"
        f"- 핵심 키워드: {keywords_text}\n\n"
        f"{bullets}\n\n"
        f"...대충 이 정도네요. 더 자세한 건 직접 읽는 편이 확실해요."
    )
    await ctx.send(text)


@bot.command(name="잔소리")
async def nag(ctx: commands.Context):
    lines = [
        "너무 무리하지 말고, 그렇다고 완전히 손 놓지도 말아요.",
        "적당히가 제일 어렵죠. 그래도 그게 제일 나아요.",
        "일은 최소한으로, 휴식은 가능한 길게. 이상적인데 잘 안 되죠.",
        "오늘 할 수 있는 만큼만 해요. 내일까지 끌고 가는 건 늘 피곤하니까.",
    ]
    await ctx.send(random.choice(lines))


@bot.command(name="출근")
async def check_in(ctx: commands.Context):
    lines = [
        "...왔네요, {user_name}.",
        "오늘도 빠지진 않았군요, {user_name}.",
        "복귀 확인했어요, {user_name}. 이제 너무 열심히만 하지 말아요.",
    ]
    await ctx.send(
        format_random(lines, ctx.author.display_name),
        allowed_mentions=discord.AllowedMentions.none(),
    )
    add_affinity(ctx.guild.id, ctx.author.id, 1)


@bot.command(name="복귀")
async def back(ctx: commands.Context):
    lines = [
        "...돌아왔네요, {user_name}.",
        "생각보다 빨리 복귀했군요, {user_name}.",
        "자리 비운 김에 좀 더 쉬다 와도 됐을 텐데요, {user_name}.",
    ]
    await ctx.send(
        format_random(lines, ctx.author.display_name),
        allowed_mentions=discord.AllowedMentions.none(),
    )
    add_affinity(ctx.guild.id, ctx.author.id, 1)


@bot.command(name="한마디")
async def one_line(ctx: commands.Context):
    lines = [
        "...결국 다 귀찮아지니까, 너무 애쓰진 말아요.",
        "완벽하게 하려다 지치는 것보단 적당히 끝내는 쪽이 낫죠.",
        "이 도서관에서 안전 같은 건 늘 부질없었어요. 그래도 버티긴 해야겠죠.",
        "일은 싫고, 맥주는 좋고. 그 정도면 충분한 기준 아닌가요.",
    ]
    await ctx.send(random.choice(lines))


@bot.event
async def on_command_error(ctx: commands.Context, error):
    if isinstance(error, commands.CommandNotFound):
        return
    if isinstance(error, commands.MissingRequiredArgument):
        await ctx.send("명령어 형식을 다시 확인해요. `!네짜흐도움`을 보면 정리돼 있어요.")
        return
    logger.warning("명령어 오류: %s", error)
    await ctx.send("...뭔가 꼬였네요. 잠깐 후에 다시 해봐요.")


# =========================
# 종료 시 저장
# =========================
async def graceful_close():
    persist_recent_messages()
    save_json(AFFINITY_FILE, affinity_data)


if __name__ == "__main__":
    try:
        bot.run(TOKEN, log_handler=None)
    finally:
        try:
            asyncio.run(graceful_close())
        except Exception:
            pass
