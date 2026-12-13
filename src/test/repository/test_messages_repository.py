from linebot.v3.messaging.models.message import Message
from src.app.model.db_model import TemporalExpenditure
from src.app.repository.messages_repository import MessagesRepository

target = MessagesRepository()


def test_get_reciept_analysis_message():
    record: TemporalExpenditure = TemporalExpenditure(
        status=TemporalExpenditure.Status.ANALYZING
    )
    message_dicts: list[dict] = target.get_reciept_analysis_message(
        record.id, record.status
    )
    result = [Message.from_dict(m) for m in message_dicts]
    # print(result)
    assert len(result) > 0


def test_get_temporal_expenditure_list():
    records: list[TemporalExpenditure] = [
        TemporalExpenditure(status=TemporalExpenditure.Status.ANALYZED)
        for _ in range(3)
    ]
    message_dicts: list[dict] = target.get_temporal_expenditure_list(records)
    print(message_dicts)
    result = [Message.from_dict(m) for m in message_dicts]
    # print(result)
    assert len(result) > 0


def test_get_receipt_registration_message_includes_warning_and_partial_action():
    message_dicts = target.get_receipt_registration_message(
        has_warning=True, is_partial=True
    )

    assert "赤色の行" in message_dicts[0]["text"]
    assert "一部の画像" in message_dicts[0]["text"]
    assert message_dicts[0]["quickReply"]["items"][0]["action"]["text"] == (
        "登録途中のレシート一覧"
    )
