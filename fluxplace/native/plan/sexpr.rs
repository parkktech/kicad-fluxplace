//! A board file as JSON: nested arrays of strings, as boardfile.parse returns them.  json.loads builds the lists much faster than Python code can.

const DEEPEST: usize = 500;

/// None for anything out of the ordinary (unbalanced, several roots, text outside the root): the Python parser decides those.
pub fn to_json(text: &[u8]) -> Option<Vec<u8>> {
    let mut out = Vec::with_capacity(text.len() + text.len() / 4);
    let (mut depth, mut closed, mut i) = (0usize, false, 0);
    while i < text.len() {
        let c = text[i];
        if space(c) {
            i += 1;
            continue;
        }
        if c == b')' {
            depth = depth.checked_sub(1)?;
            closed = depth == 0;
            out.push(b']');
            i += 1;
            continue;
        }
        if closed || (depth == 0 && c != b'(') || depth > DEEPEST {
            return None;
        }
        if !matches!(out.last(), None | Some(b'[')) {
            out.push(b',');
        }
        i = match c {
            b'(' => {
                depth += 1;
                out.push(b'[');
                i + 1
            }
            b'"' => quoted(text, i + 1, &mut out)?,
            _ => bare(text, i, &mut out)?,
        };
    }
    closed.then_some(out)
}

/// str.isspace for ASCII.
fn space(c: u8) -> bool {
    matches!(c, 9..=13 | 28..=32)
}

fn put(c: u8, out: &mut Vec<u8>) {
    match c {
        b'"' | b'\\' => out.extend([b'\\', c]),
        0..=31 => out.extend(format!("\\u{c:04x}").bytes()),
        _ => out.push(c),
    }
}

fn quoted(text: &[u8], mut i: usize, out: &mut Vec<u8>) -> Option<usize> {
    out.push(b'"');
    loop {
        match *text.get(i)? {
            b'"' => break,
            b'\\' => {
                i += 1;
                match *text.get(i)? {
                    b'n' => put(b'\n', out),
                    b't' => put(b'\t', out),
                    c => put(c, out),
                }
            }
            c => put(c, out),
        }
        i += 1;
    }
    out.push(b'"');
    Some(i + 1)
}

fn bare(text: &[u8], mut i: usize, out: &mut Vec<u8>) -> Option<usize> {
    out.push(b'"');
    while i < text.len() && !space(text[i]) && !matches!(text[i], b'(' | b')') {
        if text[i] >= 128 {
            return None; // it may be a space to Python
        }
        put(text[i], out);
        i += 1;
    }
    out.push(b'"');
    Some(i)
}
