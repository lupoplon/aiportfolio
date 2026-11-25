"""Decode tabular transport formats into the single preparation input contract."""

from datetime import date, datetime
import csv
import io
import math
import zipfile


def workbook(content, limit):
    import openpyxl

    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > limit:
                raise ValueError("Слишком большой распакованный Excel")
        return openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Не удалось прочитать Excel (.xlsx)") from exc


def sheets(content, limit):
    book = workbook(content, limit)
    try:
        return book.sheetnames
    finally:
        book.close()


def cell(value):
    if value is None or isinstance(value, float) and math.isnan(value):
        return ""
    if isinstance(value, datetime):
        if value.time().isoformat() != "00:00:00":
            raise ValueError("В датах ожидается дата без времени")
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (list, dict, tuple, bytes)):
        raise ValueError("Вложенные значения не поддерживаются: нужна плоская таблица")
    return str(value)


def normalize(content, fmt="csv", sheet=None, *, limit):
    if fmt == "csv":
        if sheet is not None:
            raise ValueError("Выбор листа применим только к Excel")
        return content, None
    book = None
    try:
        if fmt == "xlsx":
            book = workbook(content, limit)
            if sheet is None:
                if len(book.sheetnames) != 1:
                    raise ValueError("Выберите лист Excel")
                sheet = book.sheetnames[0]
            if sheet not in book.sheetnames:
                raise ValueError("Лист Excel не найден")
            rows = book[sheet].iter_rows(values_only=True)
            header = next(rows, None)
        elif fmt == "parquet":
            if sheet is not None:
                raise ValueError("Выбор листа применим только к Excel")
            import pyarrow.parquet as pq

            source = pq.ParquetFile(io.BytesIO(content))
            if (
                source.metadata.serialized_size
                + sum(
                    source.metadata.row_group(i).total_byte_size
                    for i in range(source.num_row_groups)
                )
                > limit
            ):
                raise ValueError("Слишком большой распакованный Parquet")
            header = source.schema_arrow.names
            rows = (
                tuple(row.get(name) for name in header)
                for batch in source.iter_batches(batch_size=4096)
                for row in batch.to_pylist()
            )
        else:
            raise ValueError("Поддерживаются CSV, Excel (.xlsx) и Parquet")
        if not header or any(value is None or not str(value).strip() for value in header):
            raise ValueError("В таблице нужна строка названий колонок без пустых имён")
        names = [str(value).strip() for value in header]
        if len(set(names)) != len(names):
            raise ValueError("Названия колонок не должны повторяться")
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(names)
        for row in rows:
            if any(value is not None for value in row):
                writer.writerow([cell(value) for value in row])
            if output.tell() > limit:
                raise ValueError("Слишком большая таблица")
        raw = output.getvalue().encode("utf-8")
        if len(raw) > limit:
            raise ValueError("Слишком большая таблица")
        return raw, sheet
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Не удалось прочитать таблицу: проверьте формат файла") from exc
    finally:
        if book is not None:
            book.close()
