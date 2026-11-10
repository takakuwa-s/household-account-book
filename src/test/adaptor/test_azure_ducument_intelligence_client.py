import importlib.util
import sys
from datetime import date
from pathlib import Path
from types import ModuleType, SimpleNamespace


def _load_adapter(monkeypatch):
    class FakeCredential:
        def __init__(self, key):
            self.key = key

    class FakeDocumentIntelligenceClient:
        def __init__(self, endpoint, credential, api_version):
            pass

    class FakeAnalyzeDocumentRequest:
        def __init__(self, *, bytes_source=None):
            self.bytes_source = bytes_source

    class FakePoller:
        @classmethod
        def __class_getitem__(cls, item):
            return cls

    class FakeReceiptResult:
        class Item:
            def __init__(self):
                self.name = ""
                self.price = 0
                self.remarks = ""

        def __init__(self):
            self.items = []
            self.total = None
            self.date = ""
            self.store = ""

        def set_total(self, total):
            self.total = int(total) if total is not None else None

        def append_tax(self, item_total):
            if self.total is not None and self.total > item_total:
                item = self.Item()
                item.name = "消費税"
                item.price = self.total - item_total
                self.items.append(item)

    azure = ModuleType("azure")
    azure.__path__ = []
    core = ModuleType("azure.core")
    core.__path__ = []
    credentials = ModuleType("azure.core.credentials")
    credentials.AzureKeyCredential = FakeCredential
    ai = ModuleType("azure.ai")
    ai.__path__ = []
    document_intelligence = ModuleType("azure.ai.documentintelligence")
    document_intelligence.__path__ = []
    document_intelligence.AnalyzeDocumentLROPoller = FakePoller
    document_intelligence.DocumentIntelligenceClient = FakeDocumentIntelligenceClient
    models = ModuleType("azure.ai.documentintelligence.models")
    models.AnalyzeDocumentRequest = FakeAnalyzeDocumentRequest
    models.AnalyzeResult = type("AnalyzeResult", (), {})
    models.DocumentField = dict
    models.StringIndexType = SimpleNamespace(UNICODE_CODE_POINT="unicodeCodePoint")

    for name, module in (
        ("azure", azure),
        ("azure.core", core),
        ("azure.core.credentials", credentials),
        ("azure.ai", ai),
        ("azure.ai.documentintelligence", document_intelligence),
        ("azure.ai.documentintelligence.models", models),
    ):
        monkeypatch.setitem(sys.modules, name, module)

    logger = ModuleType("src.app.config.logger")
    logger.get_app_logger = lambda name: SimpleNamespace(info=lambda message: None)
    monkeypatch.setitem(sys.modules, "src.app.config.logger", logger)
    usecase_model = ModuleType("src.app.model.usecase_model")
    usecase_model.ReceiptResult = FakeReceiptResult
    monkeypatch.setitem(sys.modules, "src.app.model.usecase_model", usecase_model)
    monkeypatch.setenv("AZURE_DOCUMENT_INTEIGENCE_ENDPOINT", "https://example.invalid")
    monkeypatch.setenv("AZURE_KEY_CREDENTIAL", "test-key")

    source = (
        Path(__file__).resolve().parents[3]
        / "src"
        / "app"
        / "adaptor"
        / "azure_ducument_intelligence_client.py"
    )
    spec = importlib.util.spec_from_file_location("azure_adapter_under_test", source)
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    return adapter


def test_analyze_receipt_uses_sdk_response_models(monkeypatch):
    adapter = _load_adapter(monkeypatch)
    image = b"receipt image bytes"
    call = {}
    item = SimpleNamespace(
        value_object={
            "TotalPrice": SimpleNamespace(
                value_currency=SimpleNamespace(amount=420.0)
            ),
            "Description": SimpleNamespace(value_string="Lunch"),
        }
    )
    fields = {
        "Items": SimpleNamespace(value_array=[item]),
        "TransactionDate": SimpleNamespace(value_date=date(2026, 11, 10)),
        "MerchantName": SimpleNamespace(value_string="Cafe"),
        "Total": SimpleNamespace(value_currency=SimpleNamespace(amount=462.0)),
    }

    class FakeClient:
        def begin_analyze_document(self, *, model_id, body, string_index_type):
            call.update(
                model_id=model_id,
                body=body,
                string_index_type=string_index_type,
            )
            return SimpleNamespace(
                result=lambda: SimpleNamespace(
                    documents=[SimpleNamespace(fields=fields)]
                )
            )

    adapter.document_intelligence_client = FakeClient()

    receipts = adapter.analyze_receipt(image)
    assert call["model_id"] == "prebuilt-receipt"
    assert call["body"].bytes_source == image
    assert call["string_index_type"] == adapter.StringIndexType.UNICODE_CODE_POINT
    assert len(receipts) == 1
    assert receipts[0].date == "2026-11-10"
    assert receipts[0].store == "Cafe"
    assert receipts[0].total == 462
    assert [(entry.name, entry.price) for entry in receipts[0].items] == [
        ("Lunch", 420),
        ("消費税", 42),
    ]
