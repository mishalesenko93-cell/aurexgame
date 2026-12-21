from aiogram.fsm.state import State, StatesGroup


class PurchaseRequest(StatesGroup):
    server = State()
    amount = State()
    username = State()
    comment = State()


class SaleRequest(StatesGroup):
    server = State()
    amount = State()
    username = State()
    comment = State()


class AdminOrderCreation(StatesGroup):
    client_id = State()
    server = State()
    amount = State()
    comment = State()


class AdminProof(StatesGroup):
    photo = State()


class AdminReject(StatesGroup):
    reason = State()


class AdminAdd(StatesGroup):
    telegram_id = State()


class Broadcast(StatesGroup):
    recipient = State()
    username = State()
    message = State()
