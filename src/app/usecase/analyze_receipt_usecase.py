import traceback
import boto3
from linebot.v3.messaging.models.message import Message
from src.app.adaptor.azure_ducument_intelligence_client import analyze_receipt
from src.app.adaptor.google_sheets_api_adaptor import (
    INVALID_ROW_COLOR,
    NEW_ROW_COLOR,
    register_expenditure,
    register_only_total,
)
from src.app.adaptor.line_messaging_api_adaptor import fetch_image, push_message
from src.app.config.logger import LogContext, get_app_logger
from src.app.model.usecase_model import ReceiptResult
from src.app.model.db_model import ImageSet, TemporalExpenditure
from src.app.repository.image_sets_repository import ImageSetsRepository
from src.app.repository.temporal_expenditures_repository import (
    TemporalExpendituresRepository,
)
from src.app.repository.messages_repository import (
    MessagesRepository,
)

# DynamoDBリソースの作成
dynamodb = boto3.resource("dynamodb", region_name="ap-northeast-1")


class AnalyzeReceiptUsecase:
    def __init__(self):
        self.temporal_expenditure_table_repository = TemporalExpendituresRepository(
            dynamodb
        )
        self.image_sets_repository = ImageSetsRepository(dynamodb)
        self.message_repository = MessagesRepository()
        self.logger = get_app_logger(__name__)

    @staticmethod
    def _has_matching_total(record: TemporalExpenditure) -> bool:
        return (
            record.data.total is not None
            and bool(record.data.items)
            and sum(item.price for item in record.data.items) == record.data.total
        )

    def execute(self, id: str) -> bool:
        """
        レシートを解析します。
        Args:
            id (str): 仮支出データのID
        Returns:
            bool: 解析が完了したかどうか
        """
        LogContext.set(temporal_expenditure_id=id)
        self.logger.info(f"レシート解析を開始します。id = {id}")
        try:
            # 1. 仮支出データを取得
            record: TemporalExpenditure = (
                self.temporal_expenditure_table_repository.get_item(id)
            )
            if record is None:
                self.logger.info("仮支出データが見つかりません")
                return True

            # 2. レシート画像を取得
            binary = fetch_image(record.line_image_id)

            # 3. レシートを解析
            result: list[ReceiptResult] = analyze_receipt(binary)

            # 4. 解析結果を保存
            new_records: list[TemporalExpenditure] = []
            registered_records: list[TemporalExpenditure] = []
            existing_records_to_delete: list[TemporalExpenditure] = []
            if result is None:
                record = (
                    self.temporal_expenditure_table_repository.update_analysis_failure(
                        id
                    )
                )
            else:
                record.status = TemporalExpenditure.Status.ANALYZED
                record.data.items = result[0].items
                record.data.total = result[0].total
                record.data.date = result[0].date
                record.data.store = result[0].store
                if record.data.items or record.data.total is not None:
                    registered_records.append(record)
                    existing_records_to_delete.append(record)
                else:
                    record = (
                        self.temporal_expenditure_table_repository.update_analysis_success(
                            id, result[0]
                        )
                    )

                records_to_write: list[dict] = []
                # 先頭のレシートは既存のrecordで処理済みのため、残りは個別のレコードとして扱います。
                for receipt_result in result[1:]:
                    new_record = TemporalExpenditure.from_another(record)
                    new_record.data.items = receipt_result.items
                    new_record.data.total = receipt_result.total
                    new_record.data.date = receipt_result.date
                    new_record.data.store = receipt_result.store
                    if new_record.data.items or new_record.data.total is not None:
                        registered_records.append(new_record)
                    else:
                        new_records.append(new_record)
                        records_to_write.append(new_record.model_dump())
                if records_to_write:
                    self.temporal_expenditure_table_repository.batch_write_items(
                        records_to_write
                    )

            for receipt_record in registered_records:
                background_color = (
                    NEW_ROW_COLOR
                    if self._has_matching_total(receipt_record)
                    else INVALID_ROW_COLOR
                )
                if receipt_record.data.items:
                    register_expenditure(
                        receipt_record.data, background_color=background_color
                    )
                elif receipt_record.data.total is not None:
                    register_only_total(
                        receipt_record.data, background_color=background_color
                    )
            if existing_records_to_delete:
                self.temporal_expenditure_table_repository.batch_delete_items(
                    [
                        {"id": receipt_record.id}
                        for receipt_record in existing_records_to_delete
                    ]
                )

            records = [record, *new_records]
            registered_ids = {
                receipt_record.id for receipt_record in registered_records
            }
            has_registered_receipts = bool(registered_records)
            has_registration_warning = any(
                not self._has_matching_total(receipt_record)
                for receipt_record in registered_records
            )

            # 5. 画像が複数枚連携されているかを確認
            if record.image_set_id is None:
                status = record.status
            else:
                status = (
                    TemporalExpenditure.Status.INVALID_IMAGE
                    if result is None
                    else TemporalExpenditure.Status.ANALYZED
                )
                image_set: ImageSet = (
                    self.image_sets_repository.update_image_meta_data_status(
                        record.image_set_id,
                        record.line_image_id,
                        status,
                        has_registered_receipts=has_registered_receipts,
                        has_registration_warning=has_registration_warning,
                    )
                )
                status = image_set.get_overall_status()
                has_registered_receipts = any(
                    image_meta_data.has_registered_receipts
                    for image_meta_data in image_set.image_meta_data
                )
                has_registration_warning = any(
                    image_meta_data.has_registration_warning
                    for image_meta_data in image_set.image_meta_data
                )
                if status == TemporalExpenditure.Status.ANALYZING:
                    self.logger.info(
                        f"画像が複数枚連携されているため、通知せずに処理を終了します。id = {id}"
                    )
                    return
                self.image_sets_repository.delete_item(record.image_set_id)

            # 6. 通知メッセージを取得
            pending_records = [
                receipt_record
                for receipt_record in records
                if receipt_record.id not in registered_ids
            ]
            if (
                has_registered_receipts
                and status == TemporalExpenditure.Status.INVALID_IMAGE
            ):
                message_dicts = (
                    self.message_repository.get_receipt_registration_message(
                        has_warning=has_registration_warning,
                        is_partial=True,
                    )
                )
            elif has_registered_receipts and not pending_records:
                message_dicts = self.message_repository.get_receipt_registration_message(
                    has_warning=has_registration_warning,
                    is_partial=False,
                )
            else:
                target_record = (
                    pending_records[0] if record.id in registered_ids else record
                )
                message_dicts = self.message_repository.get_reciept_analysis_message(
                    target_record.id, status, len(pending_records)
                )
            message = [Message.from_dict(m) for m in message_dicts]

            # 7. 通知メッセージを送信
            push_message(record.line_user_id, message)
            self.logger.info(f"全てのレシート解析処理が完了しました。id = {id}")

        except Exception:
            self.logger.info(f"レシート解析処理に失敗しました。id = {id}")
            traceback.print_exc()
            return False
        return True
