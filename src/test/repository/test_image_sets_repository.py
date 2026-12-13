from src.app.model.db_model import ImageSet, TemporalExpenditure
from src.app.repository.image_sets_repository import ImageSetsRepository


class FakeDynamoDB:
    def Table(self, _table_name):
        return object()


def test_update_image_meta_data_status_saves_registration_outcomes(monkeypatch):
    repository = ImageSetsRepository(FakeDynamoDB())
    image_set = ImageSet(
        image_set_id="set",
        total=1,
        image_meta_data=[ImageSet.ImageMetaData(line_image_id="image")],
    )
    saved_records = []
    monkeypatch.setattr(repository, "get_item", lambda _image_set_id: image_set)
    monkeypatch.setattr(repository, "put_item", saved_records.append)

    updated = repository.update_image_meta_data_status(
        image_set_id="set",
        line_image_id="image",
        status=TemporalExpenditure.Status.ANALYZED,
        has_registered_receipts=True,
        has_registration_warning=True,
    )

    metadata = updated.image_meta_data[0]
    assert metadata.status == TemporalExpenditure.Status.ANALYZED
    assert metadata.has_registered_receipts is True
    assert metadata.has_registration_warning is True
    assert saved_records == [image_set.model_dump()]
