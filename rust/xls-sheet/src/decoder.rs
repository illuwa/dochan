pub enum Cells<'a> {
    Row(u16),
    Blank(u16, u16, u16),
    Shared(u16, u16, u16, u32),
    Rk(u16, u16, u16, u32),
    Number(u16, u16, u16, u64),
    MultipleRk(u16, u16, &'a [u8]),
}

pub struct Record<'a> {
    pub end: usize,
    pub kind: u16,
    pub cells: Cells<'a>,
}

pub fn u16_at(data: &[u8], at: usize) -> u16 {
    u16::from_le_bytes([data[at], data[at + 1]])
}

pub fn u32_at(data: &[u8], at: usize) -> u32 {
    u32::from_le_bytes(data[at..at + 4].try_into().expect("four bounded bytes"))
}

pub fn next_record(data: &[u8], offset: usize) -> Option<Record<'_>> {
    let header = data.get(offset..)?.get(..4)?;
    let kind = u16_at(header, 0);
    let size = usize::from(u16_at(header, 2));
    let start = offset + 4;
    let end = start.checked_add(size)?;
    let body = data.get(start..end)?;
    let cells = match kind {
        0x0208 if size >= 2 => Cells::Row(u16_at(body, 0)),
        0x0201 | 0x0001 if size >= 6 => {
            let col = u16_at(body, 2);
            Cells::Blank(u16_at(body, 0), col, col)
        }
        0x00be | 0x00bd if size >= 8 => {
            let row = u16_at(body, 0);
            let first = u16_at(body, 2);
            let last = u16_at(body, size - 2);
            let stride = if kind == 0x00be { 2 } else { 6 };
            if first > last || last >= 256 || size - 6 != stride * usize::from(last - first + 1) {
                return None;
            }
            if kind == 0x00be {
                Cells::Blank(row, first, last)
            } else {
                Cells::MultipleRk(row, first, &body[4..size - 2])
            }
        }
        0x00fd | 0x027e if size >= 10 => {
            let row = u16_at(body, 0);
            let col = u16_at(body, 2);
            let xf = u16_at(body, 4);
            let value = u32_at(body, 6);
            if kind == 0x00fd {
                Cells::Shared(row, col, xf, value)
            } else {
                Cells::Rk(row, col, xf, value)
            }
        }
        0x0203 | 0x0003 if size >= 14 => Cells::Number(
            u16_at(body, 0),
            u16_at(body, 2),
            u16_at(body, 4),
            u64::from_le_bytes(body[6..14].try_into().expect("eight bounded bytes")),
        ),
        _ => return None,
    };
    match cells {
        Cells::Blank(_, col, _)
        | Cells::Shared(_, col, _, _)
        | Cells::Rk(_, col, _, _)
        | Cells::Number(_, col, _, _)
            if col >= 256 =>
        {
            None
        }
        _ => Some(Record { end, kind, cells }),
    }
}

/// Stable representation used to replay the Python reference with rust-anything.
pub fn decode_cell_records(data: &[u8]) -> Vec<u8> {
    let mut output = Vec::new();
    let mut offset = 0;
    while let Some(record) = next_record(data, offset) {
        let mut emit = |row: u16, col: u16, xf: u16, value: u64| {
            output.extend_from_slice(&(record.end as u64).to_le_bytes());
            output.extend_from_slice(&record.kind.to_le_bytes());
            output.extend_from_slice(&row.to_le_bytes());
            output.extend_from_slice(&col.to_le_bytes());
            output.extend_from_slice(&xf.to_le_bytes());
            output.extend_from_slice(&value.to_le_bytes());
        };
        match record.cells {
            Cells::Row(row) => emit(row, 0, 0, 0),
            Cells::Blank(row, first, last) => {
                for col in first..=last {
                    emit(row, col, 0, 0);
                }
            }
            Cells::Shared(row, col, xf, raw) | Cells::Rk(row, col, xf, raw) => {
                emit(row, col, xf, u64::from(raw));
            }
            Cells::Number(row, col, xf, raw) => emit(row, col, xf, raw),
            Cells::MultipleRk(row, first, values) => {
                for (index, value) in values.as_chunks::<6>().0.iter().enumerate() {
                    emit(
                        row,
                        first + index as u16,
                        u16_at(value, 0),
                        u64::from(u32_at(value, 2)),
                    );
                }
            }
        }
        offset = record.end;
    }
    output
}

#[cfg(test)]
mod tests {
    use super::decode_cell_records;

    #[test]
    fn complete_row_has_one_decoded_entry() {
        let row = [8, 2, 2, 0, 5, 0];
        let decoded = decode_cell_records(&row);
        assert_eq!(decoded.len(), 24);
        assert_eq!(&decoded[10..12], &[5, 0]);
        assert!(decode_cell_records(&row[..5]).is_empty());
    }
}
