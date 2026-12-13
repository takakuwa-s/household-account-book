import boto3
from src.app.model.db_model import TemporalExpenditure
from src.app.repository.temporal_expenditures_repository import (
    TemporalExpendituresRepository,
)

# DynamoDBリソースの作成
dynamodb = boto3.resource("dynamodb", region_name="ap-northeast-1")
target = TemporalExpendituresRepository(dynamodb)


def test_get_all_by_line_user_id():
    line_user_id = "test"
    test = TemporalExpenditure(line_user_id=line_user_id)
    target.put_item(test.model_dump())
    result = target.get_all_by_line_user_id(line_user_id)
    # print(result)
    assert len(result) > 0

    target.delete_item(test.id)


def test_scan_items_stops_after_max_items(monkeypatch):
    calls = []
    responses = iter(
        [
            {
                "Items": [
                    {"id": "1", "line_user_id": "test"},
                    {"id": "2", "line_user_id": "test"},
                ],
                "LastEvaluatedKey": {"id": "page-1"},
            },
            {
                "Items": [
                    {"id": str(index), "line_user_id": "test"}
                    for index in range(3, 11)
                ],
            },
        ]
    )

    class FakeTable:
        def scan(self, **kwargs):
            calls.append(kwargs)
            return next(responses)

    monkeypatch.setattr(target, "table", FakeTable())

    result = target.scan_items("filter", max_items=10)

    assert len(result) == 10
    assert [call["Limit"] for call in calls] == [10, 8]


def test_batch_delete_items_uses_batch_writer(monkeypatch):
    deleted_keys = []

    class FakeBatchWriter:
        def __enter__(self):
            return self

        def __exit__(self, _exc_type, _exc_value, _traceback):
            return False

        def delete_item(self, *, Key):
            deleted_keys.append(Key)

    class FakeTable:
        def batch_writer(self):
            return FakeBatchWriter()

    monkeypatch.setattr(target, "table", FakeTable())

    target.batch_delete_items([{"id": "first"}, {"id": "second"}])

    assert deleted_keys == [{"id": "first"}, {"id": "second"}]
