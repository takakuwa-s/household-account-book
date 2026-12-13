import os
from unittest.mock import Mock

import pytest

os.environ.setdefault("SPREADSHEET_ID", "test-spreadsheet")
os.environ.setdefault("EXPENDITURE_SHEET_NAME", "test-sheet")
os.environ.setdefault("AZURE_DOCUMENT_INTEIGENCE_ENDPOINT", "https://example.invalid")
os.environ.setdefault("AZURE_KEY_CREDENTIAL", "test-key")
os.environ.setdefault("CHANNEL_ACCESS_TOKEN", "test-token")

from src.app.model import db_model as db
from src.app.model import usecase_model as uc
from src.app.adaptor import google_sheets_api_adaptor as sheets_adaptor
from src.app.usecase import analyze_receipt_usecase as analyze_module
from src.app.usecase.analyze_receipt_usecase import AnalyzeReceiptUsecase


class FakeTemporalExpendituresRepository:
    def __init__(self, record):
        self.record = record
        self.batch_records = []
        self.batch_delete_keys = []
        self.batch_delete_calls = 0
        self.updated_ids = []

    def get_item(self, _id):
        return self.record

    def update_analysis_success(self, _id, result):
        self.updated_ids.append(_id)
        self.record.status = db.TemporalExpenditure.Status.ANALYZED
        self.record.data.items = result.items
        self.record.data.total = result.total
        self.record.data.date = result.date
        self.record.data.store = result.store
        return self.record

    def update_analysis_failure(self, _id):
        self.record.status = db.TemporalExpenditure.Status.INVALID_IMAGE
        return self.record

    def batch_write_items(self, records):
        self.batch_records.extend(
            db.TemporalExpenditure(**record) for record in records
        )

    def batch_delete_items(self, keys):
        self.batch_delete_calls += 1
        self.batch_delete_keys.extend(keys)


class FakeMessagesRepository:
    def __init__(self):
        self.analysis_request = None
        self.registration_request = None

    def get_message(self, _key):
        return [{"type": "text", "text": "登録しました"}]

    def get_receipt_registration_message(self, has_warning, is_partial):
        self.registration_request = (has_warning, is_partial)
        return [{"type": "text", "text": "登録結果"}]

    def get_reciept_analysis_message(self, record_id, status, num_receipts):
        self.analysis_request = (record_id, status, num_receipts)
        return [{"type": "text", "text": "解析完了"}]


def _make_usecase(monkeypatch, results):
    record = db.TemporalExpenditure(
        line_user_id="user",
        line_image_id="image",
        status=db.TemporalExpenditure.Status.ANALYZING,
    )
    temporal_repository = FakeTemporalExpendituresRepository(record)
    messages_repository = FakeMessagesRepository()
    usecase = AnalyzeReceiptUsecase()
    usecase.temporal_expenditure_table_repository = temporal_repository
    usecase.image_sets_repository = Mock()
    usecase.message_repository = messages_repository

    registered = []
    sent_messages = []
    monkeypatch.setattr(analyze_module, "fetch_image", lambda _image_id: b"image")
    monkeypatch.setattr(analyze_module, "analyze_receipt", lambda _binary: results)
    monkeypatch.setattr(
        analyze_module,
        "register_expenditure",
        lambda data, background_color: registered.append(
            ("items", data, background_color)
        ),
    )
    monkeypatch.setattr(
        analyze_module,
        "register_only_total",
        lambda data, background_color: registered.append(
            ("total", data, background_color)
        ),
    )
    monkeypatch.setattr(
        analyze_module,
        "push_message",
        lambda user_id, message: sent_messages.append((user_id, message)),
    )
    return (
        usecase,
        record,
        temporal_repository,
        messages_repository,
        registered,
        sent_messages,
    )


def _receipt(total, prices):
    return uc.ReceiptResult(
        total=total,
        items=[
            uc.ReceiptResult.Item(name=f"item-{i}", price=price)
            for i, price in enumerate(prices)
        ],
    )


def test_execute_only_deletes_existing_record_when_auto_registering_receipts(
    monkeypatch,
):
    (
        usecase,
        record,
        temporal_repository,
        _messages_repository,
        registered,
        sent_messages,
    ) = _make_usecase(
        monkeypatch,
        [
            _receipt(total=10, prices=[4, 6]),
            _receipt(total=5, prices=[5]),
        ],
    )

    assert usecase.execute(record.id)

    assert len(registered) == 2
    assert registered[0] == ("items", record.data, analyze_module.NEW_ROW_COLOR)
    assert registered[1][0] == "items"
    assert registered[1][1].total == 5
    assert registered[1][2] == analyze_module.NEW_ROW_COLOR
    assert temporal_repository.updated_ids == []
    assert temporal_repository.batch_records == []
    assert temporal_repository.batch_delete_calls == 1
    assert temporal_repository.batch_delete_keys == [{"id": record.id}]
    assert _messages_repository.registration_request == (False, False)
    assert sent_messages[0][0] == "user"
    assert sent_messages[0][1][0].text == "登録結果"


@pytest.mark.parametrize(
    ("total", "prices", "registration_type"),
    [(10, [4], "items"), (None, [4], "items"), (0, [], "total")],
)
def test_execute_registers_problem_receipts_in_red(
    monkeypatch, total, prices, registration_type
):
    (
        usecase,
        record,
        temporal_repository,
        messages_repository,
        registered,
        _sent_messages,
    ) = _make_usecase(monkeypatch, [_receipt(total=total, prices=prices)])

    assert usecase.execute(record.id)

    assert len(registered) == 1
    assert registered[0][0] == registration_type
    assert registered[0][1].total == total
    assert registered[0][2] == analyze_module.INVALID_ROW_COLOR
    assert temporal_repository.updated_ids == []
    assert temporal_repository.batch_delete_calls == 1
    assert temporal_repository.batch_delete_keys == [{"id": record.id}]
    assert messages_repository.registration_request == (True, False)
    assert messages_repository.analysis_request is None


def test_execute_registers_each_receipt_with_matching_background_color(monkeypatch):
    (
        usecase,
        record,
        temporal_repository,
        messages_repository,
        registered,
        _sent_messages,
    ) = _make_usecase(
        monkeypatch,
        [
            _receipt(total=10, prices=[4]),
            _receipt(total=5, prices=[5]),
            _receipt(total=20, prices=[5]),
        ],
    )

    assert usecase.execute(record.id)

    assert [entry[1].total for entry in registered] == [10, 5, 20]
    assert [entry[2] for entry in registered] == [
        analyze_module.INVALID_ROW_COLOR,
        analyze_module.NEW_ROW_COLOR,
        analyze_module.INVALID_ROW_COLOR,
    ]
    assert temporal_repository.batch_records == []
    assert temporal_repository.batch_delete_calls == 1
    assert temporal_repository.batch_delete_keys == [{"id": record.id}]
    assert messages_repository.registration_request == (True, False)
    assert messages_repository.analysis_request is None


def test_execute_notifies_partial_registration_for_failed_image_set(monkeypatch):
    (
        usecase,
        record,
        _temporal_repository,
        messages_repository,
        _registered,
        _sent_messages,
    ) = _make_usecase(monkeypatch, [_receipt(total=5, prices=[5])])
    record.image_set_id = "set"
    image_set = db.ImageSet(
        image_set_id="set",
        total=2,
        image_meta_data=[
            db.ImageSet.ImageMetaData(
                line_image_id="image",
                status=db.TemporalExpenditure.Status.ANALYZED,
                has_registered_receipts=True,
            ),
            db.ImageSet.ImageMetaData(
                line_image_id="another-image",
                status=db.TemporalExpenditure.Status.INVALID_IMAGE,
                has_registered_receipts=True,
                has_registration_warning=True,
            ),
        ],
    )
    usecase.image_sets_repository.update_image_meta_data_status.return_value = (
        image_set
    )

    assert usecase.execute(record.id)

    assert messages_repository.registration_request == (True, True)


def test_execute_keeps_failure_notification_when_no_receipt_was_registered(monkeypatch):
    (
        usecase,
        record,
        temporal_repository,
        messages_repository,
        registered,
        _sent_messages,
    ) = _make_usecase(monkeypatch, None)

    assert usecase.execute(record.id)

    assert registered == []
    assert temporal_repository.batch_delete_calls == 0
    assert messages_repository.registration_request is None
    assert messages_repository.analysis_request == (
        record.id,
        db.TemporalExpenditure.Status.INVALID_IMAGE,
        1,
    )


@pytest.mark.parametrize(
    "register_function",
    [sheets_adaptor.register_expenditure, sheets_adaptor.register_only_total],
)
def test_spreadsheet_registration_uses_requested_background_color(
    monkeypatch, register_function
):
    append_calls = []
    monkeypatch.setattr(
        sheets_adaptor,
        "append_data_to_spreadsheet",
        lambda *args: append_calls.append(args),
    )
    account_book_input = uc.AccountBookInput(
        date="2026-12-10",
        total=5,
        items=[uc.ReceiptResult.Item(name="item", price=5)],
    )

    register_function(account_book_input, analyze_module.INVALID_ROW_COLOR)

    assert append_calls[0][-1] == analyze_module.INVALID_ROW_COLOR


def test_append_applies_background_color_after_writing(monkeypatch):
    sheet = Mock()
    sheet.row_count = 1
    sheet.get_all_values.return_value = [["header"]]
    sheet.update = Mock()
    sheet.format = Mock()
    worksheet = Mock()
    worksheet.worksheet.return_value = sheet
    monkeypatch.setattr(sheets_adaptor.client, "open_by_key", lambda _id: worksheet)

    sheets_adaptor.append_data_to_spreadsheet(
        "test-spreadsheet",
        "test-sheet",
        [["2026/12/10", "item", "store", 5]],
        "#f2a6a6",
    )

    sheet.update.assert_called_once_with(
        range_name="A2:D2",
        values=[["2026/12/10", "item", "store", 5]],
        value_input_option="USER_ENTERED",
    )
    sheet.format.assert_called_once_with(
        "A2:D2",
        {
            "backgroundColor": {
                "red": 242 / 255,
                "green": 166 / 255,
                "blue": 166 / 255,
            }
        },
    )
