import datetime
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple, TypedDict


def _now() -> datetime.datetime:
	"""Return the current UTC timestamp."""
	return datetime.datetime.utcnow()


def _normalize_option(option: str) -> str:
	return (option or "").strip().lower()


@dataclass
class BetEntry:
	user_id: int
	username: str
	option: str
	amount: int


class BetPayout(TypedDict):
	user_id: int
	username: str
	bet_amount: int
	payout: int


@dataclass
class Bet:
	channel_id: int
	question: str
	options: List[str]
	created_by: int
	created_by_name: str
	created_at: datetime.datetime
	close_time: Optional[datetime.datetime]
	is_open: bool = True
	bets: Dict[int, BetEntry] = field(default_factory=dict)
	option_totals: Dict[str, int] = field(default_factory=dict)
	total_pool: int = 0
	option_aliases: Dict[str, str] = field(init=False, default_factory=dict)

	def __post_init__(self) -> None:
		self.options = [opt.strip() for opt in self.options]
		self.option_aliases = {_normalize_option(opt): opt for opt in self.options}
		self.option_totals = {opt: 0 for opt in self.options}

	def normalize_option(self, option: str) -> Optional[str]:
		return self.option_aliases.get(_normalize_option(option))


ACTIVE_BETS: Dict[int, Bet] = {}


def has_active_bet(channel_id: int) -> bool:
	return channel_id in ACTIVE_BETS


def get_active_bet(channel_id: int) -> Optional[Bet]:
	return ACTIVE_BETS.get(channel_id)


def list_active_bets() -> Iterable[Bet]:
	return list(ACTIVE_BETS.values())


def open_bet(
	channel_id: int,
	question: str,
	options: List[str],
	created_by: int,
	created_by_name: str,
	close_after_minutes: Optional[int] = None,
) -> Bet:
	if has_active_bet(channel_id):
		raise ValueError("本頻道已有進行中的賭盤，請先結算或取消。")

	filtered_options: List[str] = []
	seen: set[str] = set()
	for option in options:
		normalized = _normalize_option(option)
		if not normalized:
			continue
		if normalized in seen:
			continue
		seen.add(normalized)
		filtered_options.append(option.strip())

	if len(filtered_options) < 2:
		raise ValueError("至少需要兩個不重複的選項。")

	opened_at = _now()
	close_time: Optional[datetime.datetime] = None
	if close_after_minutes and close_after_minutes > 0:
		close_time = opened_at + datetime.timedelta(minutes=close_after_minutes)

	bet = Bet(
		channel_id=channel_id,
		question=question.strip(),
		options=filtered_options,
		created_by=created_by,
		created_by_name=created_by_name,
		created_at=opened_at,
		close_time=close_time,
	)

	ACTIVE_BETS[channel_id] = bet
	return bet


def auto_close_if_needed(bet: Bet) -> bool:
	if bet.is_open and bet.close_time and _now() >= bet.close_time:
		bet.is_open = False
		return True
	return False


def place_bet(
	channel_id: int,
	user_id: int,
	username: str,
	option: str,
	amount: int,
) -> Tuple[Bet, BetEntry, bool]:
	if amount <= 0:
		raise ValueError("下注金額必須大於 0。")

	bet = get_active_bet(channel_id)
	if not bet:
		raise ValueError("此頻道沒有進行中的賭盤。")

	auto_close_if_needed(bet)
	if not bet.is_open:
		raise ValueError("賭盤已停止下注。")

	canonical_option = bet.normalize_option(option)
	if not canonical_option:
		raise ValueError("找不到對應的下注選項，請確認拼字。")

	existing_entry = bet.bets.get(user_id)
	if existing_entry and existing_entry.option != canonical_option:
		raise ValueError("你已經在其他選項下注，無法更換。")

	is_new_entry = existing_entry is None
	if is_new_entry:
		entry = BetEntry(user_id=user_id, username=username, option=canonical_option, amount=amount)
		bet.bets[user_id] = entry
	else:
		entry = existing_entry
		entry.amount += amount

	bet.option_totals[canonical_option] += amount
	bet.total_pool += amount
	return bet, entry, is_new_entry


def close_betting(channel_id: int) -> Bet:
	bet = get_active_bet(channel_id)
	if not bet:
		raise ValueError("此頻道沒有進行中的賭盤。")

	auto_close_if_needed(bet)
	bet.is_open = False
	return bet


def cancel_bet(channel_id: int) -> Bet:
	bet = get_active_bet(channel_id)
	if not bet:
		raise ValueError("此頻道沒有進行中的賭盤。")

	bet.is_open = False
	ACTIVE_BETS.pop(channel_id, None)
	return bet


def resolve_bet(channel_id: int, winning_option: str) -> Tuple[Bet, List[BetPayout]]:
	bet = get_active_bet(channel_id)
	if not bet:
		raise ValueError("此頻道沒有進行中的賭盤。")

	canonical_option = bet.normalize_option(winning_option)
	if not canonical_option:
		raise ValueError("找不到對應的結算選項，請確認拼字。")

	close_betting(channel_id)

	winners = [entry for entry in bet.bets.values() if entry.option == canonical_option]
	pool = bet.total_pool

	if not winners:
		ACTIVE_BETS.pop(channel_id, None)
		return bet, []

	total_winning_amount = sum(entry.amount for entry in winners)
	if total_winning_amount <= 0:
		ACTIVE_BETS.pop(channel_id, None)
		return bet, []

	allocations: List[Dict[str, object]] = []
	distributed = 0
	for entry in winners:
		raw_share = pool * entry.amount
		payout = raw_share // total_winning_amount
		remainder = raw_share % total_winning_amount
		allocations.append({"entry": entry, "payout": payout, "remainder": remainder})
		distributed += payout

	leftover = pool - distributed
	if leftover > 0:
		allocations.sort(key=lambda item: (item["remainder"], item["entry"].amount), reverse=True)
		for index in range(min(leftover, len(allocations))):
			allocations[index]["payout"] += 1

	results: List[BetPayout] = []
	for allocation in allocations:
		entry = allocation["entry"]
		payout = int(allocation["payout"])
		results.append(
			BetPayout(
				user_id=entry.user_id,
				username=entry.username,
				bet_amount=entry.amount,
				payout=payout,
			)
		)

	ACTIVE_BETS.pop(channel_id, None)
	return bet, results
