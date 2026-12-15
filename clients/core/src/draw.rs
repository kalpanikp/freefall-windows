//! Drawing on the person's screen (protocol `x-draw`): the brain sends shapes,
//! labels, ink and answer cards as ordinary command lines. They never post
//! input; the client turns them into screen coordinates for the app's
//! overlay and acknowledges them with `observed.via = overlay`.
//!
//! Coordinates arrive in frame pixels (or as `#N`, an element of the table
//! the command names) and leave as global screen points, like pointer lines.

use serde::Serialize;

use crate::plan::Mapping;

pub const VERBS: [&str; 16] = [
    "box",
    "highlight",
    "circle",
    "ellipse",
    "line",
    "arrow",
    "stroke",
    "step",
    "label",
    "card",
    "text",
    "pen",
    "marker",
    "erase",
    "clear",
    "answer",
];
const COLORS: [&str; 16] = [
    "red", "orange", "yellow", "green", "mint", "teal", "cyan", "blue", "indigo", "purple", "pink", "brown", "gray",
    "white", "black", "grey",
];
pub const MAX_TEXT: usize = 4000;

/// One drawing, in global screen points, ready for the overlay.
#[derive(Debug, Clone, PartialEq, Serialize, Default)]
pub struct Draw {
    pub shape: String,
    /// Shape-dependent points: box/ellipse [x0,y0],[x1,y1]; circle [cx,cy];
    /// line/arrow/stroke/pen/marker every point in order; step/label/card/text/answer anchor.
    pub pts: Vec<[f64; 2]>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub r: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub text: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub k: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub color: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub width: Option<f64>,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub keep: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub straight: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub speed: Option<String>,
}

pub fn is_draw(line: &str) -> bool {
    let verb = line.split_whitespace().next().unwrap_or("").to_ascii_lowercase();
    VERBS.contains(&verb.as_str())
}

#[derive(Debug, Clone, PartialEq)]
enum Tok {
    Word(String),
    Quoted(String),
}

fn tokenize(line: &str) -> Result<Vec<Tok>, String> {
    let mut out = Vec::new();
    let mut chars = line.chars().peekable();
    while let Some(&c) = chars.peek() {
        if c.is_whitespace() || c == ',' {
            chars.next();
            continue;
        }
        if c == '"' {
            chars.next();
            let mut s = String::new();
            loop {
                match chars.next() {
                    None => return Err("unterminated quote".into()),
                    Some('\\') => match chars.next() {
                        Some('n') => s.push('\n'),
                        Some('t') => s.push('\t'),
                        Some(o) => s.push(o),
                        None => return Err("unterminated quote".into()),
                    },
                    Some('"') => break,
                    Some(o) => s.push(o),
                }
            }
            out.push(Tok::Quoted(s));
        } else {
            let mut s = String::new();
            while let Some(&c) = chars.peek() {
                if c.is_whitespace() || c == ',' {
                    break;
                }
                s.push(c);
                chars.next();
            }
            out.push(Tok::Word(s));
        }
    }
    Ok(out)
}

fn num(t: &str) -> Option<f64> {
    let v: f64 = t.parse().ok()?;
    v.is_finite().then_some(v)
}

/// Parse a draw line. `element` is the frame-pixel rect `[x, y, w, h]` of
/// the `#N` the command names, when it names one.
pub fn parse(line: &str, map: &Mapping, element: Option<[i64; 4]>) -> Result<Draw, String> {
    let toks = tokenize(line)?;
    let mut it = toks.into_iter();
    let verb = match it.next() {
        Some(Tok::Word(w)) => w.to_ascii_lowercase(),
        _ => return Err("empty draw line".into()),
    };
    let mut d = Draw {
        shape: if verb == "highlight" {
            "box".into()
        } else {
            verb.clone()
        },
        ..Default::default()
    };
    let mut nums: Vec<f64> = Vec::new();
    let mut el = false;
    for t in it {
        match t {
            Tok::Quoted(s) => {
                if s.chars().count() > MAX_TEXT {
                    return Err("draw text too long".into());
                }
                d.text = Some(s);
            }
            Tok::Word(w) => {
                let lw = w.to_ascii_lowercase();
                if let Some(id) = w.strip_prefix('@') {
                    if id.is_empty()
                        || id.len() > 24
                        || !id.chars().all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-')
                    {
                        return Err("bad drawing id".into());
                    }
                    d.id = Some(id.into());
                } else if w.starts_with('#') && w[1..].chars().all(|c| c.is_ascii_digit()) && w.len() > 1 {
                    el = true;
                } else if let Some(v) = num(&w) {
                    nums.push(v);
                } else if let Some(c) = lw.strip_prefix("color=") {
                    d.color = Some(color(c)?);
                } else if COLORS.contains(&lw.as_str()) {
                    d.color = Some(color(&lw)?);
                } else if let Some(v) = lw.strip_prefix("width=") {
                    d.width = Some(num(v).filter(|v| (1.0..=24.0).contains(v)).ok_or("width is 1..24")?);
                } else if let Some(v) = lw.strip_prefix("speed=") {
                    d.speed = Some(v.into());
                } else if lw == "keep" {
                    d.keep = true;
                } else if lw == "straight" {
                    d.straight = true;
                } else if lw.starts_with("icon=") {
                    // Icons are SF Symbols on macOS; this client shows none.
                } else {
                    return Err(format!("unknown draw option {w}"));
                }
            }
        }
    }
    let g = |x: f64, y: f64| -> [f64; 2] {
        let sx = map.region[2] / map.frame[0] as f64;
        let sy = map.region[3] / map.frame[1] as f64;
        [map.region[0] + x * sx, map.region[1] + y * sy]
    };
    let scale = map.region[2] / map.frame[0] as f64;
    let rect = |r: [f64; 4]| vec![g(r[0], r[1]), g(r[0] + r[2], r[1] + r[3])];
    let el_rect = if el {
        Some(element.ok_or("stale_target")?.map(|v| v as f64))
    } else {
        None
    };
    let need = |n: usize| -> Result<(), String> {
        if nums.len() < n {
            Err(format!("{verb} needs {n} numbers"))
        } else {
            Ok(())
        }
    };
    match d.shape.as_str() {
        "box" | "ellipse" => {
            let r = match el_rect {
                Some(r) => r,
                None => {
                    need(4)?;
                    [nums[0], nums[1], nums[2], nums[3]]
                }
            };
            if r[2] <= 0.0 || r[3] <= 0.0 {
                return Err("empty rectangle".into());
            }
            d.pts = rect(r);
        }
        "circle" => match el_rect {
            Some(r) => {
                d.pts = vec![g(r[0] + r[2] / 2.0, r[1] + r[3] / 2.0)];
                d.r = Some(r[2].max(r[3]) / 2.0 * scale + 6.0);
            }
            None => {
                need(3)?;
                d.pts = vec![g(nums[0], nums[1])];
                d.r = Some(nums[2].abs() * scale);
            }
        },
        "line" | "arrow" => match (el_rect, d.shape.as_str()) {
            (Some(r), "arrow") => {
                // Point at the element from its lower left.
                let tip = [r[0] + r[2] / 2.0, r[1] + r[3]];
                d.pts = vec![g(tip[0] - 80.0, tip[1] + 70.0), g(tip[0], tip[1] + 4.0)];
            }
            _ => {
                need(4)?;
                d.pts = vec![g(nums[0], nums[1]), g(nums[2], nums[3])];
            }
        },
        "stroke" => {
            if nums.len() < 4 || nums.len() % 2 == 1 || nums.len() > 96 {
                return Err("stroke takes 2..48 points".into());
            }
            d.pts = nums.chunks(2).map(|p| g(p[0], p[1])).collect();
        }
        "pen" | "marker" => {
            if nums.len() < 4 || nums.len() % 2 == 1 || nums.len() > 130 {
                return Err(format!("{verb} takes X Y then 1..64 moves"));
            }
            let (mut x, mut y) = (nums[0], nums[1]);
            d.pts.push(g(x, y));
            for m in nums[2..].chunks(2) {
                x += m[0];
                y += m[1];
                d.pts.push(g(x, y));
            }
        }
        "step" => {
            need(1)?;
            let k = nums[0];
            if !(1.0..=99.0).contains(&k) || k.fract() != 0.0 {
                return Err("step number is 1..99".into());
            }
            d.k = Some(k as u32);
            d.pts = vec![anchor(&nums[1..], el_rect, &g)?];
        }
        "label" | "card" | "text" | "answer" => {
            let t = d.text.as_deref().unwrap_or("");
            if t.trim().is_empty() {
                return Err(format!("{verb} needs quoted text"));
            }
            let cap = match d.shape.as_str() {
                "label" => 120,
                "card" | "text" => 600,
                _ => MAX_TEXT,
            };
            if t.chars().count() > cap {
                return Err(format!("{verb} text is at most {cap} characters"));
            }
            d.pts = if d.shape == "answer" && nums.is_empty() && el_rect.is_none() {
                Vec::new() // the overlay places a free answer card itself
            } else {
                vec![anchor(&nums, el_rect, &g)?]
            };
        }
        "erase" => {
            if d.id.is_none() {
                need(4)?;
                d.pts = rect([nums[0], nums[1], nums[2], nums[3]]);
            }
        }
        "clear" => {}
        _ => return Err(format!("unknown draw verb {verb}")),
    }
    Ok(d)
}

fn anchor(nums: &[f64], el: Option<[f64; 4]>, g: &impl Fn(f64, f64) -> [f64; 2]) -> Result<[f64; 2], String> {
    if let Some(r) = el {
        return Ok(g(r[0] + r[2], r[1])); // beside the element's top right
    }
    if nums.len() < 2 {
        return Err("needs X Y or #N".into());
    }
    Ok(g(nums[0], nums[1]))
}

fn color(c: &str) -> Result<String, String> {
    let c = c.trim().to_ascii_lowercase();
    if COLORS.contains(&c.as_str()) {
        return Ok(c);
    }
    let hex = c.strip_prefix('#').ok_or("unknown color")?;
    if matches!(hex.len(), 6 | 8) && hex.chars().all(|ch| ch.is_ascii_hexdigit()) {
        return Ok(c);
    }
    Err("unknown color".into())
}

/// The screen rectangle a drawing covers, for the secure-field rule.
pub fn bounds(d: &Draw) -> Option<[f64; 4]> {
    if d.pts.is_empty() {
        return None;
    }
    let pad = d.r.unwrap_or(0.0);
    let (mut x0, mut y0, mut x1, mut y1) = (f64::MAX, f64::MAX, f64::MIN, f64::MIN);
    for p in &d.pts {
        x0 = x0.min(p[0] - pad);
        y0 = y0.min(p[1] - pad);
        x1 = x1.max(p[0] + pad);
        y1 = y1.max(p[1] + pad);
    }
    // Text grows right and down from its anchor.
    if d.text.is_some() {
        x1 += 240.0;
        y1 += 40.0;
    }
    Some([x0, y0, x1 - x0, y1 - y0])
}

pub fn intersects(a: [f64; 4], b: [f64; 4]) -> bool {
    a[0] < b[0] + b[2] && b[0] < a[0] + a[2] && a[1] < b[1] + b[3] && b[1] < a[1] + a[3]
}

#[cfg(test)]
mod tests {
    use super::*;

    const M: Mapping = Mapping {
        region: [100.0, 50.0, 2000.0, 1000.0],
        frame: [1000, 500],
    };

    #[test]
    fn shapes_map_to_screen_points() {
        let d = parse(r#"circle 100 100 20 "here" @c1 red keep"#, &M, None).unwrap();
        assert_eq!(d.pts, vec![[300.0, 250.0]]);
        assert_eq!(
            (d.r, d.text.as_deref(), d.id.as_deref()),
            (Some(40.0), Some("here"), Some("c1"))
        );
        assert!(d.keep && d.color.as_deref() == Some("red"));
        let b = parse("highlight 0 0 10 10 color=#ff000080", &M, None).unwrap();
        assert_eq!(
            (b.shape.as_str(), b.pts.clone()),
            ("box", vec![[100.0, 50.0], [120.0, 70.0]])
        );
        let p = parse("pen 10 10 5 0 0 5", &M, None).unwrap();
        assert_eq!(p.pts, vec![[120.0, 70.0], [130.0, 70.0], [130.0, 80.0]]);
        let s = parse(r#"step 2 #4 "Then here""#, &M, Some([10, 10, 20, 10])).unwrap();
        assert_eq!((s.k, s.pts.clone()), (Some(2), vec![[160.0, 70.0]]));
        assert!(parse(r#"answer "**Yes.**\nIt is.""#, &M, None).unwrap().pts.is_empty());
        assert_eq!(parse("clear", &M, None).unwrap().shape, "clear");
        assert_eq!(parse("erase @c1", &M, None).unwrap().id.as_deref(), Some("c1"));
    }

    #[test]
    fn bad_lines_are_refused() {
        for bad in [
            "circle 1 2",
            "box 1 2 0 5",
            "label 1 2",
            "step 100 1 1",
            "circle 1 2 3 color=chartreuse",
            "box #3",
            "circle 1 2 3 @bad!id",
            "stroke 1 2",
            "line 1 2 3 4 width=99",
            r#"label 1 1 "unterminated"#,
        ] {
            assert!(parse(bad, &M, None).is_err(), "{bad}");
        }
        assert!(is_draw("Circle 1 2 3") && !is_draw("click 1 2"));
    }

    #[test]
    fn secure_field_overlap() {
        let d = parse("box 0 0 10 10", &M, None).unwrap();
        let r = bounds(&d).unwrap();
        assert!(intersects(r, [110.0, 60.0, 5.0, 5.0]));
        assert!(!intersects(r, [500.0, 500.0, 5.0, 5.0]));
    }
}
