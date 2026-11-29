#![forbid(unsafe_code)]

mod decoder;

use decoder::{Cells, next_record, u16_at, u32_at};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PySet, PyString};

type SheetState = (Py<PyDict>, Py<PyDict>, Py<PySet>, Py<PyList>);
type Formats = (Py<PyList>, Py<PyList>, Vec<bool>, Vec<bool>);
type NumberFormatter = (Py<PyAny>, Py<PyAny>, bool, Py<PyAny>);

#[pyclass]
struct SheetCellReader {
    data: Py<PyBytes>,
    cells: Py<PyDict>,
    fonts: Py<PyDict>,
    rows: Py<PySet>,
    strings: Py<PyList>,
    formats: Py<PyList>,
    flags: Py<PyList>,
    plain_text_formats: Vec<bool>,
    general_number_formats: Vec<bool>,
    numeric_string: Py<PyAny>,
    format_number: Py<PyAny>,
    date_1904: bool,
    formatter: Py<PyAny>,
    limit: usize,
    empty: Py<PyString>,
}

#[pymethods]
impl SheetCellReader {
    #[new]
    fn new(
        py: Python<'_>,
        data: Py<PyBytes>,
        state: SheetState,
        formats: Formats,
        number: NumberFormatter,
        limit: usize,
    ) -> Self {
        let (cells, fonts, rows, strings) = state;
        let (formats, flags, plain_text_formats, general_number_formats) = formats;
        let (numeric_string, format_number, date_1904, formatter) = number;
        Self {
            data,
            cells,
            fonts,
            rows,
            strings,
            formats,
            flags,
            plain_text_formats,
            general_number_formats,
            numeric_string,
            format_number,
            date_1904,
            formatter,
            limit,
            empty: PyString::new(py, "").unbind(),
        }
    }

    fn apply(&self, py: Python<'_>, start: usize) -> PyResult<usize> {
        let data = self.data.bind(py).as_bytes();
        let cells = self.cells.bind(py);
        let empty = self.empty.bind(py);
        let rows = self.rows.bind(py);
        let strings = self.strings.bind(py);
        let fonts = self.fonts.bind(py);
        let flags = self.flags.bind(py);
        let mut offset = start;

        while let Some(record) = next_record(data, offset) {
            let remaining = self.limit.saturating_sub(cells.len());
            match record.cells {
                Cells::Row(row) => rows.add(row)?,
                Cells::Blank(row, first, last) if usize::from(last - first + 1) <= remaining => {
                    for col in first..=last {
                        let coord = (row, col).into_pyobject(py)?;
                        if !cells.contains(&coord)? {
                            cells.set_item(&coord, empty)?;
                        }
                    }
                }
                Cells::Shared(row, col, xf, index) if remaining > 0 => {
                    if !self
                        .plain_text_formats
                        .get(usize::from(xf))
                        .copied()
                        .unwrap_or(true)
                    {
                        break;
                    }
                    let index = index as usize;
                    let value = if index < strings.len() {
                        let value = strings.get_item(index)?;
                        if !value.is_exact_instance_of::<PyString>() {
                            break;
                        }
                        value
                    } else {
                        empty.clone().into_any()
                    };
                    let coord = (row, col).into_pyobject(py)?;
                    set_font(fonts, flags, &coord, xf)?;
                    cells.set_item(&coord, value)?;
                }
                Cells::Number(row, col, xf, bits) if remaining > 0 => {
                    let coord = (row, col).into_pyobject(py)?;
                    set_font(fonts, flags, &coord, xf)?;
                    cells.set_item(&coord, self.number(py, xf, f64::from_bits(bits))?)?;
                }
                Cells::Rk(row, col, xf, bits) if remaining > 0 => {
                    cells.set_item((row, col), self.number(py, xf, rk_number(bits))?)?;
                }
                Cells::MultipleRk(row, first, values) if values.len() / 6 <= remaining => {
                    for (index, raw) in values.as_chunks::<6>().0.iter().enumerate() {
                        let value = self.number(py, u16_at(raw, 0), rk_number(u32_at(raw, 2)))?;
                        cells.set_item((row, first + index as u16), value)?;
                    }
                }
                _ => break,
            }
            offset = record.end;
        }
        Ok(offset)
    }
}

impl SheetCellReader {
    fn number<'py>(&self, py: Python<'py>, xf: u16, value: f64) -> PyResult<Bound<'py, PyAny>> {
        let formats = self.formats.bind(py);
        let xf = usize::from(xf);
        let format = if xf < formats.len() {
            formats.get_item(xf)?
        } else {
            self.empty.bind(py).clone().into_any()
        };
        // General formatting prints exact integers below 10^15 as decimal text.
        // Retain the original float, including the sign bit of zero, for charts.
        if self.general_number_formats.get(xf).copied().unwrap_or(true)
            && value.abs() < 1_000_000_000_000_000.0
            && value == value.trunc()
        {
            let text = (value as i64).to_string();
            return self.numeric_string.bind(py).call1((text, value, &format));
        }
        self.format_number
            .bind(py)
            .call1((value, &format, self.date_1904, self.formatter.bind(py)))
    }
}

fn set_font(
    fonts: &Bound<'_, PyDict>,
    flags: &Bound<'_, PyList>,
    coord: &Bound<'_, pyo3::types::PyTuple>,
    xf: u16,
) -> PyResult<()> {
    let xf = usize::from(xf);
    if xf < flags.len() {
        let font = flags.get_item(xf)?;
        if !font.is_none() {
            fonts.set_item(coord, &font)?;
        }
    }
    Ok(())
}

#[pyfunction]
fn decode_cell_records<'py>(py: Python<'py>, data: &Bound<'_, PyBytes>) -> Bound<'py, PyBytes> {
    PyBytes::new(py, &decoder::decode_cell_records(data.as_bytes()))
}

#[pymodule]
fn _xls_sheet_rust_pilot(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<SheetCellReader>()?;
    module.add_function(wrap_pyfunction!(decode_cell_records, module)?)?;
    Ok(())
}

fn rk_number(raw: u32) -> f64 {
    let value = if raw & 2 != 0 {
        f64::from((raw as i32) >> 2)
    } else {
        f64::from_bits(u64::from(raw & !3) << 32)
    };
    if raw & 1 != 0 { value / 100.0 } else { value }
}

#[cfg(test)]
mod tests {
    use super::rk_number;

    #[test]
    fn preserves_rk_sign_scaling_and_float_encoding() {
        assert_eq!(rk_number(0xffff_fff6), -3.0);
        assert_eq!(rk_number(0xffff_fff7), -0.03);
        assert_eq!(rk_number(0x3ff8_0000), 1.5);
    }
}
