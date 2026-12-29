use rune::{AppSpec, Color, Cursor, Cx, El, Pixels, TextStyle, col, el, row, text};
use std::sync::LazyLock;

static MARK: LazyLock<Pixels> = LazyLock::new(|| {
    let image = rune::image::png_rgba8(include_bytes!("mark.png")).unwrap();
    Pixels::from_rgba(image.width(), image.height(), image.into_raw())
});

struct Job {
    title: &'static str,
    area: &'static str,
    stage: usize,
    brief: &'static str,
    result: &'static str,
}

const STAGES: [&str; 3] = ["To do", "In progress", "Done"];
const JOBS: [Job; 6] = [
    Job {
        title: "Draw the ferry route",
        area: "Routes",
        stage: 1,
        brief: "Trace the crossing from the pier to the outer island. Leave a gap where the line meets each landing.",
        result: "A dashed route with a landing mark at each end.",
    },
    Job {
        title: "Label the piers",
        area: "Lettering",
        stage: 0,
        brief: "Set the pier labels along the shore. Keep the letters clear of the waterline and the ferry stops.",
        result: "A label sheet with one name per pier.",
    },
    Job {
        title: "Mark shallow water",
        area: "Depth",
        stage: 1,
        brief: "Shade the sandbanks with a fine dot pattern. Keep the channel clear so the route is easy to follow.",
        result: "A depth layer that also reads well in print.",
    },
    Job {
        title: "Check the map key",
        area: "Symbols",
        stage: 0,
        brief: "Compare the symbols in the key with the ones on the map. Check the two lighthouse marks at print size.",
        result: "A map key with a matching symbol for each landmark.",
    },
    Job {
        title: "Outline the islands",
        area: "Coastline",
        stage: 2,
        brief: "Smooth the island edges without losing the narrow inlet between the rocks.",
        result: "The outline keeps the inlet visible at the smallest scale.",
    },
    Job {
        title: "Set the scale bar",
        area: "Print",
        stage: 2,
        brief: "Place the scale below the map key. Align its first tick with the left edge of the labels.",
        result: "The scale bar fits below the key with room for the units.",
    },
];

#[derive(Default)]
struct Board {
    selected: usize,
    dark: bool,
}

fn label(value: &str, size: f32, weight: f32, color: Color) -> El {
    text(value.to_owned())
        .font(TextStyle::new(size, weight))
        .color(color)
}

fn page(board: &Board, cx: &mut Cx<Board>) -> El {
    let (width, height) = cx.window_size();
    let choose = |light, dark| Color::srgb(if board.dark { dark } else { light });
    let bg = choose(0xf6f7fa, 0x14151b);
    let surface = choose(0xffffff, 0x1e2029);
    let ink = choose(0x1e2030, 0xf3f4fa);
    let muted = choose(0x616678, 0xb2b6c8);
    let line = choose(0xdfe2eb, 0x353745);
    let accent = choose(0x6741c9, 0xb7a1ff);
    let tint = choose(0xf0ebff, 0x30294a);
    let colors = [
        muted,
        choose(0x2267b6, 0x80baff),
        choose(0x117659, 0x61d8b2),
    ];
    let status = |stage: usize| {
        row()
            .center_y()
            .gap(8.0)
            .child(el().size(8.0, 8.0).radius(4.0).fill(colors[stage]))
            .child(label(STAGES[stage], 13.0, 500.0, colors[stage]))
    };

    let rail = (width * 0.18).clamp(170.0, 232.0).round();
    let panel = (width * 0.31).clamp(282.0, 410.0).round();
    let pad = if width < 1100.0 { 18.0 } else { 32.0 };
    let list = width - rail - panel - 2.0 * pad;
    let gap = if height < 780.0 { 10.0 } else { 14.0 };
    let card = ((height - 150.0 - pad - 5.0 * gap) / 6.0)
        .floor()
        .min(112.0);

    let mut sidebar = col()
        .w(rail)
        .h_full()
        .px(16.0)
        .fill(surface)
        .child(
            row()
                .h(68.0)
                .center_y()
                .gap(10.0)
                .child(el().size(21.0, 30.0).pixels(&MARK))
                .child(label("OpenBoard", 17.0, 600.0, ink)),
        )
        .child(
            row()
                .mt(16.0)
                .h(42.0)
                .px(12.0)
                .center_y()
                .justify_between()
                .radius(9.0)
                .fill(tint)
                .child(label("Jobs", 15.0, 600.0, accent))
                .child(label(&JOBS.len().to_string(), 14.0, 600.0, accent)),
        )
        .child(label("Overview", 13.0, 600.0, muted).mt(36.0).ml(12.0));
    for stage in 0..STAGES.len() {
        let count = JOBS.iter().filter(|job| job.stage == stage).count();
        sidebar = sidebar.child(
            row()
                .h(38.0)
                .px(12.0)
                .center_y()
                .justify_between()
                .child(status(stage))
                .child(label(&count.to_string(), 13.0, 500.0, ink)),
        );
    }

    let mode = if board.dark {
        "Light mode"
    } else {
        "Dark mode"
    };
    let top = row()
        .w_full()
        .h(68.0)
        .px(pad)
        .center_y()
        .justify_between()
        .fill(surface)
        .child(label("Island map", 18.0, 600.0, ink))
        .child(
            el().key("theme")
                .role("button")
                .label(mode)
                .focusable(true)
                .press_on_return()
                .cursor(Cursor::Pointer)
                .size(112.0, 36.0)
                .center()
                .border(1.0, line)
                .radius(9.0)
                .hover_fill(tint)
                .on_press(|b: &mut Board| b.dark = !b.dark)
                .child(label(mode, 14.0, 500.0, ink)),
        );
    let mut cards = col().w(list).gap(gap);
    for (i, job) in JOBS.iter().enumerate() {
        let active = board.selected == i;
        let card_row = row()
            .key(format!("job-{i}"))
            .role("button")
            .label(job.title)
            .focusable(true)
            .press_on_return()
            .cursor(Cursor::Pointer)
            .w_full()
            .h(card)
            .px(18.0)
            .center_y()
            .justify_between()
            .radius(12.0)
            .border(1.0, if active { accent } else { line })
            .fill(if active { tint } else { surface })
            .hover_fill(tint)
            .on_press(move |b: &mut Board| b.selected = i)
            .child(
                col()
                    .gap(6.0)
                    .child(label(job.title, 16.0, 600.0, ink))
                    .child(label(
                        &format!("#0{}   /   {}", i + 1, job.area),
                        13.0,
                        400.0,
                        muted,
                    )),
            )
            .child(status(job.stage));
        cards = cards.child(card_row);
    }
    let job = &JOBS[board.selected];
    let details = col()
        .key("details")
        .w(panel)
        .h_full()
        .padding(pad)
        .fill(surface)
        .child(label(
            &format!("Job #0{}   /   {}", board.selected + 1, job.area),
            14.0,
            500.0,
            muted,
        ))
        .child(
            label(job.title, 22.0, 600.0, ink)
                .key(format!("detail-{}", board.selected))
                .w_full()
                .wrap()
                .mt(16.0),
        )
        .child(status(job.stage).mt(12.0))
        .child(el().h(1.0).w_full().fill(line).mt(28.0))
        .child(label("Brief", 15.0, 600.0, ink).mt(24.0))
        .child(
            label(job.brief, 15.0, 400.0, muted)
                .w_full()
                .wrap()
                .mt(10.0),
        )
        .child(
            label(
                if job.stage == 2 {
                    "Result"
                } else {
                    "Expected result"
                },
                15.0,
                600.0,
                ink,
            )
            .mt(28.0),
        )
        .child(
            label(job.result, 15.0, 400.0, muted)
                .w_full()
                .wrap()
                .mt(10.0),
        );
    row().w_full().h_full().fill(bg).child(sidebar).child(
        col().w(width - rail).h_full().child(top).child(
            row()
                .w_full()
                .h(height - 68.0)
                .child(
                    col()
                        .w(list + 2.0 * pad)
                        .px(pad)
                        .child(
                            row()
                                .h(82.0)
                                .center_y()
                                .child(label("Jobs", 26.0, 600.0, ink)),
                        )
                        .child(cards),
                )
                .child(details),
        ),
    )
}

fn main() {
    rune::run(AppSpec {
        min_size: Some((900.0, 640.0)),
        ..AppSpec::new("OpenBoard", (1440.0, 900.0), Board::default, page)
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    use rune::{Env, Runtime};

    fn open(size: (f32, f32)) -> Runtime<Board> {
        let env = Env {
            system_dark: false,
            scale: 1.0,
        };
        let mut app = Runtime::new(Board::default(), page, size, env);
        app.frame(0.0);
        app
    }

    fn click(app: &mut Runtime<Board>, key: &str) {
        let (x, y) = app.find(key).unwrap();
        app.pointer_down(x, y);
        app.pointer_up(x, y);
        app.frame(0.016);
    }

    #[test]
    fn changing_theme_keeps_the_selected_job_open() {
        let mut app = open((900.0, 700.0));
        assert!(app.find("detail-0").is_some());
        click(&mut app, "job-3");
        assert!(app.find("detail-0").is_none());
        assert!(app.find("detail-3").is_some());
        click(&mut app, "theme");
        assert!(app.state.dark);
        assert!(app.find("detail-3").is_some());
    }

    #[test]
    fn equal_rows_fit_beside_the_details() {
        for (width, height) in [(900.0, 700.0), (1440.0, 900.0)] {
            let app = open((width, height));
            let [left, _, w, h] = app.presented("job-0").unwrap().0;
            let [right, _, panel, _] = app.presented("details").unwrap().0;
            assert!(w >= 300.0 && h >= 62.0 && panel >= 260.0);
            assert!(left + w < right && right + panel <= width);
            let mut bottom = 0.0;
            for i in 0..6 {
                let [x, y, cw, ch] = app.presented(&format!("job-{i}")).unwrap().0;
                assert_eq!((x, cw, ch), (left, w, h));
                assert!(y > bottom && y + ch <= height);
                bottom = y + ch;
            }
        }
    }
}
