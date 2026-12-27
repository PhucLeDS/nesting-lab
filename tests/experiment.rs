//! The `experiment` command: configs, the Sparrow gate, limits and output.
use clap::Parser;
use hpfn::{
    Instance, Placement, Solution,
    cad::Axis,
    engine,
    engine::{StripJob, compact_strip},
    experiment::{Config, Finish, Source, solve, turn_pieces},
    geom::{Bounds, rotate},
    io::{emit, parse_instance, read_instance},
    solve::{Options, solve as solve_hpfn},
    validate::{Mode, validate},
};
use serde_json::{Value, json};
use std::{
    fs,
    path::PathBuf,
    process::Command,
    time::{Duration, Instant},
};

const PLAN: &str = include_str!("experiment_configs.json");
const PLAN_4CPU: &str = include_str!("../bench/plan_v5_4cpu.json");
const PLAN_W2: &str = include_str!("../bench/plan_w2_4cpu.json");
const PLAN_DOT3: &str = include_str!("../bench/plan_dot3_4cpu.json");
const PLAN_DOT4: &str = include_str!("../bench/plan_dot4_4cpu.json");
const PLAN_DELA4: &str = include_str!("../bench/plan_dela4_4cpu.json");
const PLAN_LOC5A: &str = include_str!("../bench/plan_loc5a_4cpu.json");
const PLAN_LOC5B: &str = include_str!("../bench/plan_loc5b_4cpu.json");
const PLAN_LOC6: &str = include_str!("../bench/plan_loc6_4cpu.json");
const PLAN_LOC7: &str = include_str!("../bench/plan_loc7_4cpu.json");
/// HR, HE, PE and KT as commit 0e8fe3f read them, before the fourth study.
const CONFIGS_DOT3: &str = include_str!("configs_dot3.txt");
const SPARROW_EXIT: i32 = 70;

/// Configs of the 16 codes for the new binary, as the lab writes them.
fn configs_of(plan: &str) -> Vec<(String, Value)> {
    let plan: Value = serde_json::from_str(plan).unwrap();
    plan["codes"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|c| c["exe"] == "new")
        .map(|c| {
            let id = c["id"].as_str().unwrap().to_owned();
            let mut cfg = plan["common_config"].clone();
            for (k, v) in c["config"].as_object().unwrap() {
                cfg[k] = v.clone();
            }
            cfg["code"] = json!(id);
            (id, cfg)
        })
        .collect()
}

fn configs() -> Vec<(String, Value)> {
    configs_of(PLAN)
}

/// The new codes of the second study.
fn configs_w2() -> Vec<(String, Value)> {
    let mut all = configs_of(PLAN_W2);
    let new = [
        "PA", "PX", "PY", "CY", "HT", "HE", "TM", "TP", "PE", "CR", "CG", "CD", "PZ",
    ];
    all.retain(|(id, _)| new.contains(&id.as_str()));
    all
}

fn config(code: &str) -> Value {
    let all = configs().into_iter().chain(configs_w2());
    all.into_iter().find(|(id, _)| id == code).unwrap().1
}

fn parse(cfg: &Value) -> Result<Config, String> {
    Config::parse(&cfg.to_string())
}

/// The same config with every limit scaled down to `deadline` seconds.
fn quick(mut cfg: Value, deadline: f64) -> Value {
    let k = (deadline - 1.5) / 108.5;
    cfg["deadline_s"] = json!(deadline);
    cfg["stop_s"] = json!(deadline - 1.5);
    cfg["repair_until_s"] = json!(100. * k);
    let spare = cfg.get("spare").is_some();
    let mut scale = |section: &str, keys: &[&str]| {
        for key in keys {
            cfg[section][*key] = json!(cfg[section][*key].as_f64().unwrap() * k);
        }
    };
    scale("hpfn", &["cell_budget_s", "double_s", "squeeze_s"]);
    scale("finish_rules", &["squeeze_first_s", "repair_min_s"]);
    if spare {
        scale("spare", &["cad_build_s"]);
    }
    scale(
        "cad",
        &[
            "build_until_s",
            "build_until_squeeze_only_s",
            "build_until_no_finish_s",
            "rebuild_max_s",
            "pattern_s_per_type",
        ],
    );
    cfg
}

fn small_sheet() -> Instance {
    parse_instance(
        r#"{"L":700,"W":400,"pieces":[
            {"id":"a","quantity":2,"vertices":[[0,0],[130,0],[110,70],[20,70]]},
            {"id":"b","quantity":1,"vertices":[[0,0],[90,0],[90,40],[40,40],[40,90],[0,90]]},
            {"id":"c","quantity":1,"vertices":[[0,0],[60,10],[20,50]]}]}"#,
    )
    .unwrap()
}

fn strict(inst: &Instance, sol: &Solution) -> (usize, usize) {
    let report = validate(inst, &emit(inst, sol), Mode::Strict).unwrap();
    (report.n_valid, report.ne)
}

fn hpfn_defaults(threads: usize, lane_workers: usize) -> String {
    // Written out by hand from the plan, not read back from the solver.
    let opts = Options {
        deadline: 110.,
        threads,
        lane_workers,
        cell_budget: Some(35.),
        double: 2,
        double_secs: 10.,
        squeeze_secs: 30.,
        squeeze_max: 0.02,
        race_secs: Some(0.),
        ..Default::default()
    };
    format!("{opts:?}")
}

#[test]
fn solve_flags_of_the_baseline_give_its_options() {
    #[derive(Parser)]
    struct Cli {
        _action: String,
        _input: PathBuf,
        #[arg(short)]
        _output: PathBuf,
        #[command(flatten)]
        options: Options,
    }
    for (plan, threads, workers) in [(PLAN, 8, 2), (PLAN_4CPU, 4, 1), (PLAN_DOT3, 4, 1)] {
        let plan: Value = serde_json::from_str(plan).unwrap();
        let codes = plan["codes"].as_array().unwrap();
        let h0 = codes.iter().find(|c| c["id"] == "H0").unwrap();
        let args = h0["args"].as_array().unwrap().iter().map(|a| {
            a.as_str()
                .unwrap()
                .replace("{threads}", &threads.to_string())
                .replace("{lane_workers}", &workers.to_string())
        });
        let cli = Cli::try_parse_from(std::iter::once("hpfn".to_owned()).chain(args)).unwrap();
        assert_eq!(
            format!("{:?}", cli.options),
            hpfn_defaults(threads, workers)
        );
    }
}

#[test]
fn the_plain_config_is_the_baseline() {
    for (plan, threads, workers) in [(PLAN, 8, 2), (PLAN_4CPU, 4, 1)] {
        let (_, cfg) = configs_of(plan).swap_remove(0);
        assert_eq!(cfg["code"], "HR");
        assert_eq!(
            format!("{:?}", parse(&cfg).unwrap().options().unwrap()),
            hpfn_defaults(threads, workers)
        );
    }

    let inst = small_sheet();
    let cfg = parse(&quick(config("HR"), 6.)).unwrap();
    let (sol, stats) = solve(&inst, &cfg, Instant::now()).unwrap();
    assert_eq!(strict(&inst, &sol), (stats.n, 0));
    assert_eq!((stats.builder_runs, stats.stop_reason), (0, "solve"));
    assert!(stats.strips.is_empty() && stats.attempts.is_empty());
}

#[test]
fn all_configs_parse_and_bad_ones_are_refused() {
    let all = configs();
    assert_eq!(all.len(), 16);
    for (id, cfg) in &all {
        let parsed = parse(cfg).unwrap_or_else(|e| panic!("{id}: {e}"));
        assert_eq!(&parsed.code, id);
        let source = match id.as_bytes()[0] {
            b'H' => Source::Hpfn,
            b'C' => Source::Cad,
            _ => Source::Both,
        };
        assert_eq!(parsed.source, source, "{id}");
        let pure = ["CQ", "CA", "CN", "CB", "CL", "CU"].contains(&id.as_str());
        assert_eq!(parsed.forbid_sparrow, pure, "{id}");
    }
    let bad = |code: &str, change: &dyn Fn(&mut Value)| {
        let mut cfg = config(code);
        change(&mut cfg);
        assert!(parse(&cfg).is_err(), "{cfg}");
    };
    bad("CA", &|c| c["extra"] = json!(1));
    bad("CA", &|c| c["cad"]["extra"] = json!(1));
    for section in ["", "hpfn", "finish_rules", "cad", "anneal"] {
        let keys = config("CA");
        let keys = if section.is_empty() {
            &keys
        } else {
            &keys[section]
        };
        for key in keys.as_object().unwrap().keys() {
            bad("CA", &|c| {
                let part = if section.is_empty() {
                    c
                } else {
                    &mut c[section]
                };
                part.as_object_mut().unwrap().remove(key);
            });
        }
    }
    bad("CA", &|c| c["source"] = json!("sparrow"));
    bad("CA", &|c| c["finish"] = json!(["anneal"]));
    bad("CA", &|c| c["finish"] = json!(["anneal", "squeeze"]));
    bad("CA", &|c| c["finish"] = json!(["squeeze", "squeeze"]));
    bad("CA", &|c| c["cad_builders"] = json!([]));
    bad("CA", &|c| c["cad_builders"] = json!(["band", "band"]));
    bad("HA", &|c| c["finish"] = json!([]));
    bad("MA", &|c| c["finish"] = json!([]));
    bad("HA", &|c| c["cad_alternate"] = json!(false));
    bad("HA", &|c| c["cad_builders"] = json!(["left"]));
    for code in ["HR", "HA", "CS", "CX", "MQ", "MA"] {
        bad(code, &|c| c["forbid_sparrow"] = json!(true));
    }
    bad("CA", &|c| c["stop_s"] = json!(109));
    bad("CA", &|c| c["repair_until_s"] = json!(109));
    bad("CA", &|c| c["cad"]["grid_mm"] = json!(2));
    bad("CA", &|c| c["hpfn"]["tile_unit"] = json!("x"));
}

#[test]
fn codes_of_the_second_study_parse_and_change_no_old_one() {
    let old = configs_of(PLAN_4CPU);
    let mut seen = 0;
    for (id, cfg) in configs_of(PLAN_W2) {
        let mut parsed = parse(&cfg).unwrap_or_else(|e| panic!("{id}: {e}"));
        let Some((_, before)) = old.iter().find(|(code, _)| *code == id) else {
            continue;
        };
        // Old plans have no settings for the new steps. The rest is the same.
        parsed.spare = None;
        parsed.cell_tuned = None;
        parsed.portfolio = None;
        parsed.relax = None;
        parsed.tempering = None;
        let before = parse(before).unwrap();
        assert_eq!(format!("{parsed:?}"), format!("{before:?}"), "{id}");
        seen += 1;
    }
    assert_eq!(seen, 4);

    let bad = |code: &str, change: &dyn Fn(&mut Value)| {
        let mut cfg = config(code);
        change(&mut cfg);
        assert!(parse(&cfg).is_err(), "{cfg}");
    };
    bad("PA", &|c| c["finish"] = json!(["squeeze"]));
    bad("PA", &|c| c["source"] = json!("both"));
    bad("PA", &|c| c["spare_time"] = json!("cells"));
    bad("PA", &|c| c["spare"] = Value::Null);
    bad("PA", &|c| c["spare"]["cad_build_s"] = json!(0));
    bad("PA", &|c| c["spare"]["build_threads"] = json!(0));
    bad("PA", &|c| c["spare"]["extra"] = json!(0));
    bad("PA", &|c| c["forbid_sparrow"] = json!(true));
    bad("CY", &|c| c["cad_axes"] = json!(["y"]));
    bad("CY", &|c| c["cad_axes"] = json!([]));
    bad("CY", &|c| c["cell_tuning"] = json!("tuned"));
    bad("HT", &|c| c["cad_axes"] = json!(["x", "y"]));
    bad("HT", &|c| c["cell_tuned"] = Value::Null);
    bad("HT", &|c| c["cell_tuned"]["strike_limit"] = json!(0));
    bad("HE", &|c| c["cell_tuned"]["eps"] = json!(0));
    bad("CR", &|c| c["cad_axes"] = json!(["x", "y"]));
    bad("CR", &|c| c["cad_builders"] = json!(["rows", "left"]));
    bad("CR", &|c| c["rows"]["fill"] = json!("short_edge"));
    bad("CR", &|c| c["rows"]["grid_mm"] = json!(2));
    bad("CR", &|c| c["rows"]["types_per_row"] = json!(3));
    bad("CR", &|c| c["rows"]["extra"] = json!(3));
    bad("CG", &|c| c["finish"] = json!(["relax_anneal"]));
    bad("CG", &|c| c["finish"] = json!(["squeeze", "tempering"]));
    bad("CG", &|c| c["relax"] = Value::Null);
    bad("CG", &|c| c["relax"]["share"] = json!([0.5]));
    bad("CD", &|c| c["relax"] = Value::Null);
    bad("CD", &|c| c["portfolio"] = Value::Null);
    bad("CD", &|c| c["portfolio"]["tempering"] = json!(0));
    bad("CD", &|c| c["tempering"]["T_mm"] = json!([0.02, 0.05]));
    bad("CD", &|c| {
        c["tempering"]["T_mm"] = json!([0.05, 0.02, 0.13, 0.4])
    });
    bad("CD", &|c| c["source"] = json!("hpfn"));
    bad("TM", &|c| c["source"] = json!("cad"));
    bad("TP", &|c| c["cell_tuned"] = Value::Null);
    bad("PZ", &|c| c["spare"] = Value::Null);
    bad("PZ", &|c| c["relax"] = Value::Null);
}

fn code_of(plan: &str, code: &str) -> Value {
    let all = configs_of(plan);
    all.into_iter().find(|(id, _)| id == code).unwrap().1
}

/// The keys of later studies are off by default, so old codes stay the same.
#[test]
fn later_studies_change_no_old_code() {
    let off = [
        ", starts: 1, share_from: 0.4",
        ", unsuited: None",
        ", cut_both: false, cut_sparse: 0.0, rebuild: 0.0, big_first: 0.0",
        ", second_cell: false, from_tile: false",
        ", patience: 100, strikes: 2, quit_behind: false, samples: 1.0",
        ", use_rest: false, press_more_s: 0.0, bold_press: false",
        ", explore: 0.8, step: 0.001, spread: 0.25, raise: 0.8, decay: 0.95",
        ", keep: 3, coarse: 1.0, reach_mm: 350.0, quick_ends: false",
        ", quick_moves: false, quick_polish: false",
        ", tile_s: 0.0, size_cuts: 0, dense: 0.86",
    ];
    let text = |plan: &str, code: &str| {
        let text = format!("{:?}", parse(&code_of(plan, code)).unwrap());
        off.iter().fold(text, |text, key| text.replace(key, ""))
    };
    let before: Vec<_> = CONFIGS_DOT3.lines().collect();
    for (code, before) in ["HR", "HE", "PE", "KT", "GT"].iter().zip(&before) {
        assert!(before.contains(&format!("code: \"{code}\"")));
        assert_eq!(text(PLAN_DOT3, code), *before, "{code}");
    }
    assert_eq!(text(PLAN_DOT4, "KT"), before[3]);
    assert_eq!(text(PLAN_DELA4, "KT"), before[3]);
    assert_eq!(text(PLAN_DELA4, "PE"), before[2]);
    assert_eq!(text(PLAN_LOC5A, "KT"), before[3]);
    assert_eq!(text(PLAN_LOC5A, "GT"), before[4]);
    let seed = |seed: &str| before[3].replace("seed: 42", seed);
    assert_eq!(text(PLAN_LOC6, "KT"), seed("seed: 20042"));
    let kf = text(PLAN_LOC7, "KF").replace("code: \"KF\"", "code: \"KT\"");
    assert_eq!(kf, seed("seed: 50042"));
}

#[test]
fn codes_of_the_fourth_study_differ_only_in_their_keys() {
    let kt = code_of(PLAN_DOT4, "KT");
    let mut codes = Vec::new();
    for (id, cfg) in configs_of(PLAN_DOT4) {
        let mut want = kt.clone();
        want["code"] = json!(id);
        let period = &mut want["period"];
        if id.contains('A') {
            period["starts"] = json!(2);
        }
        if id.contains('B') {
            period["share_from"] = json!(0.2);
        }
        if id.contains('C') {
            period["cell_s"] = json!(90);
            period["run_s"] = json!(90);
            period["cap_s"] = json!(10);
        }
        assert_eq!(cfg, want, "{id}");
        parse(&cfg).unwrap();
        codes.push(id);
    }
    let all = ["KT", "KA", "KB", "KC", "KAB", "KAC", "KBC", "KABC"];
    assert_eq!(codes, all);
    assert_eq!(code_of(PLAN_DELA4, "KABC"), code_of(PLAN_DOT4, "KABC"));

    // KE holds KT and, for other pieces, all of PE with the final nudge.
    let mut ke = code_of(PLAN_DELA4, "KE");
    let mut other = ke.as_object_mut().unwrap().remove("unsuited").unwrap();
    ke["code"] = json!("KT");
    assert_eq!(ke, kt);
    assert_eq!(other["final_nudge"], json!(true));
    other.as_object_mut().unwrap().remove("final_nudge");
    other["code"] = json!("PE");
    assert_eq!(other, code_of(PLAN_DOT3, "PE"));

    let bad = |plan: &str, code: &str, change: &dyn Fn(&mut Value)| {
        let mut cfg = code_of(plan, code);
        change(&mut cfg);
        assert!(parse(&cfg).is_err(), "{cfg}");
    };
    bad(PLAN_DOT4, "KA", &|c| c["period"]["starts"] = json!(0));
    bad(PLAN_DOT4, "KA", &|c| c["period"]["starts"] = json!(6));
    bad(PLAN_DOT4, "KA", &|c| c["period"]["run_s"] = json!(41));
    bad(PLAN_DOT4, "KB", &|c| c["period"]["share_from"] = json!(0));
    bad(PLAN_DOT4, "KB", &|c| c["period"]["share_from"] = json!(1.1));
    let ke = code_of(PLAN_DELA4, "KE");
    bad(PLAN_DELA4, "KE", &|c| c["source"] = json!("hpfn"));
    bad(PLAN_DELA4, "KE", &|c| c["unsuited"] = ke.clone());
    bad(PLAN_DELA4, "KE", &|c| c["unsuited"]["stop_s"] = json!(109));
}

#[test]
fn codes_of_the_fifth_study_differ_only_in_their_keys() {
    let kt = code_of(PLAN_LOC5A, "KT");
    let mut codes = Vec::new();
    for (id, cfg) in configs_of(PLAN_LOC5A) {
        let tile_first = id.starts_with('G');
        let mut want = match tile_first {
            true => code_of(PLAN_DOT3, "GT"),
            false => kt.clone(),
        };
        want["code"] = json!(id);
        let period = &mut want["period"];
        for key in id[1..].chars().filter(|_| !tile_first && id != "KT") {
            let (name, value) = match key {
                'D' => ("cut_both", json!(true)),
                'T' => ("cut_sparse", json!(0.7)),
                'L' => ("rebuild", json!(0.7)),
                'N' => ("big_first", json!(0.25)),
                _ => ("second_cell", json!(true)),
            };
            period[name] = value;
        }
        if id == "GV" {
            period["from_tile"] = json!(true);
        }
        assert_eq!(cfg, want, "{id}");
        parse(&cfg).unwrap();
        codes.push(id);
    }
    let all = "KT KNH KLH KLN KTH KTN KTL KTLNH KDH KDN KDL KDLNH KDT KDTNH KDTLH KDTLN GT GV";
    assert_eq!(codes, all.split(' ').collect::<Vec<_>>());

    // KT0 is KT with the other program. The second plan has another seed.
    let mut plans = [PLAN_LOC5A, PLAN_LOC5B].map(|p| serde_json::from_str::<Value>(p).unwrap());
    let codes = plans[0]["codes"].as_array().unwrap();
    let kt0 = codes.iter().find(|c| c["id"] == "KT0").unwrap();
    assert_eq!(
        (&kt0["exe"], &kt0["config"]),
        (&json!("plain"), &codes[0]["config"])
    );
    assert_eq!(plans[0]["common_config"]["seed"], json!(42));
    assert_eq!(plans[1]["common_config"]["seed"], json!(7042));
    plans[1]["common_config"]["seed"] = json!(42);
    assert_eq!(plans[0], plans[1]);

    let mut cfg = kt;
    cfg["period"]["from_tile"] = json!(true);
    assert!(parse(&cfg).is_err(), "a tile for a run without tiles");
}

#[test]
fn codes_of_the_sixth_study_differ_only_in_their_keys_and_seeds() {
    let [five, six] = [PLAN_LOC5A, PLAN_LOC6].map(|p| serde_json::from_str::<Value>(p).unwrap());
    let mut want = five["codes"].as_array().unwrap().clone();
    let kt = want[0].clone();
    for id in ["KPS", "KPQ", "KPM", "KSQ", "KSM", "KQM", "KPSQM"] {
        let mut code = kt.clone();
        code["id"] = json!(id);
        code.as_object_mut().unwrap().remove("role");
        for key in id[1..].chars() {
            let (name, value) = match key {
                'P' => ("patience", json!(50)),
                'S' => ("strikes", json!(1)),
                'Q' => ("quit_behind", json!(true)),
                _ => ("samples", json!(0.5)),
            };
            code["config"]["period"][name] = value;
        }
        want.push(code);
    }
    // All of them once more with another seed. The baseline is the first KT only.
    for i in 0..want.len() {
        let mut code = want[i].clone();
        code["id"] = json!(format!("{}2", code["id"].as_str().unwrap()));
        code["config"]["seed"] = json!(30042);
        code.as_object_mut().unwrap().remove("role");
        want.push(code);
    }
    let codes = six["codes"].as_array().unwrap();
    assert_eq!(codes.len(), 52);
    for (code, want) in codes.iter().zip(&mut want) {
        if code["id"].as_str().unwrap()[1..].contains(['P', 'S', 'Q', 'M']) {
            want["label"] = code["label"].clone();
        }
        assert_eq!(code, want);
        let mut cfg = six["common_config"].clone();
        for (k, v) in code["config"].as_object().unwrap() {
            cfg[k] = v.clone();
        }
        cfg["code"] = code["id"].clone();
        parse(&cfg).unwrap();
    }
    let mut common = six["common_config"].clone();
    assert_eq!(common["seed"], json!(20042));
    common["seed"] = json!(42);
    assert_eq!(common, five["common_config"]);
}

#[test]
fn codes_of_the_seventh_study_differ_only_in_their_keys_and_seeds() {
    let [six, seven] = [PLAN_LOC6, PLAN_LOC7].map(|p| serde_json::from_str::<Value>(p).unwrap());
    let kt = six["codes"][0].clone();
    let codes = seven["codes"].as_array().unwrap();
    assert_eq!((codes.len(), &six["files"]), (68, &seven["files"]));
    let mut common = seven["common_config"].clone();
    assert_eq!(common["seed"], json!(50042));
    common["seed"] = json!(20042);
    assert_eq!(common, six["common_config"]);

    // KT with the old program, KF with the new one, and 32 codes on the new base.
    assert_eq!(
        (&codes[0]["id"], &codes[0]["exe"]),
        (&json!("KT"), &json!("old"))
    );
    assert_eq!(
        (&codes[1]["id"], &codes[1]["exe"]),
        (&json!("KF"), &json!("new"))
    );
    assert_eq!(
        [&codes[0]["config"], &codes[1]["config"]],
        [&kt["config"]; 2]
    );
    // The new base is KT with the key that the sixth study kept.
    let mut base = kt["config"]["period"].clone();
    base["big_first"] = json!(0.25);
    let mut seen = [0; 16];
    for (i, code) in codes[2..34].iter().enumerate() {
        let id = format!("L{i:02}");
        assert_eq!((&code["id"], &code["exe"]), (&json!(id), &json!("new")));
        let keys = code["keys"].as_str().unwrap();
        let mut want = kt["config"].clone();
        let (mut stop, mut cap) = (108.5, 18.);
        want["period"] = base.clone();
        let period = &mut want["period"];
        for key in keys.chars() {
            seen[key as usize - 'A' as usize] += 1;
            let (name, value) = match key {
                'A' => ("tile_s", json!(4.)),
                'B' => {
                    period["bold_press"] = json!(true);
                    ("press_more_s", json!(5.))
                }
                'C' => {
                    stop = 114.;
                    ("use_rest", json!(true))
                }
                'D' => ("share_from", json!(0.3)),
                'E' => ("explore", json!(0.7)),
                'F' => ("second_cell", json!(true)),
                'G' => {
                    cap = 13.;
                    continue;
                }
                'H' => ("step", json!(0.0005)),
                'I' => ("spread", json!(0.5)),
                'J' => ("raise", json!(0.3)),
                'K' => ("decay", json!(0.9)),
                'L' => ("size_cuts", json!(5)),
                'M' => ("quick_polish", json!(true)),
                'N' => ("dense", json!(0.9)),
                'O' => ("reach_mm", json!(500.)),
                _ => {
                    period["patience"] = json!(200);
                    ("samples", json!(1.5))
                }
            };
            period[name] = value;
        }
        // What starts the program, the ends and the squeeze have in common.
        let cell = stop - cap - 6. - 2.5;
        period["cell_s"] = json!(cell);
        period["run_s"] = json!(cell);
        period["cap_s"] = json!(cap);
        period["keep_s"] = json!(6.);
        if keys.contains('C') {
            want["stop_s"] = json!(stop);
            want["deadline_s"] = json!(115.5);
        }
        assert_eq!(code["config"], want, "{id}");
    }
    assert_eq!(seen, [16; 16]);

    for (code, again) in codes[..34].iter().zip(&codes[34..]) {
        let mut want = code.clone();
        want["id"] = json!(format!("{}s2", code["id"].as_str().unwrap()));
        want["config"]["seed"] = json!(60042);
        want.as_object_mut().unwrap().remove("role");
        assert_eq!(*again, want);
        for code in [code, again] {
            let mut cfg = seven["common_config"].clone();
            for (k, v) in code["config"].as_object().unwrap() {
                cfg[k] = v.clone();
            }
            cfg["code"] = code["id"].clone();
            let cfg = parse(&cfg).unwrap();
            // The lab stops a run after 120 s.
            assert!(cfg.deadline_s <= 115.5);
        }
    }
}

/// GV searches its cell from a tile of the plain solver, GT from random places.
#[test]
fn a_cell_from_a_tile_ends_in_a_checked_layout() {
    let inst = parse_instance(
        r#"{"L":3000,"W":400,"pieces":[
            {"id":"a","quantity":2,"vertices":[[0,0],[190,0],[0,250]]},
            {"id":"b","quantity":1,"vertices":[[0,0],[120,0],[120,60],[60,60],[60,180],[0,180]]}]}"#,
    )
    .unwrap();
    for code in ["GT", "GV"] {
        // Shorter runs leave no spare time for a cell.
        let cfg = parse(&quick(code_of(PLAN_LOC5A, code), 32.)).unwrap();
        let (sol, stats) = solve(&inst, &cfg, Instant::now()).unwrap();
        assert_eq!(strict(&inst, &sol), (stats.n, 0));
        assert!(!stats.period.is_empty(), "{code}");
        assert!(stats.period.iter().all(|p| p.shortened > 0), "{code}");
    }
}

/// KE searches a cell where the pieces suit one, and else starts as PE does.
#[test]
fn unsuited_pieces_get_the_other_config_from_the_start() {
    let suited = parse_instance(
        r#"{"L":3000,"W":400,"pieces":[
            {"id":"a","quantity":2,"vertices":[[0,0],[190,0],[0,250]]},
            {"id":"b","quantity":1,"vertices":[[0,0],[120,0],[120,60],[60,60],[60,180],[0,180]]}]}"#,
    )
    .unwrap();
    // One tiny set does not fill the height of the sheet.
    let tiny = parse_instance(
        r#"{"L":700,"W":400,"pieces":[
            {"id":"s","quantity":1,"vertices":[[0,0],[60,0],[60,50],[0,50]]}]}"#,
    )
    .unwrap();
    let mut cfg = quick(code_of(PLAN_DELA4, "KE"), 9.);
    cfg["unsuited"] = quick(cfg["unsuited"].clone(), 9.);
    let cfg = parse(&cfg).unwrap();
    std::thread::scope(|s| {
        for (inst, cell) in [(&suited, true), (&tiny, false)] {
            let cfg = &cfg;
            s.spawn(move || {
                let start = Instant::now();
                let (sol, stats) = solve(inst, cfg, start).unwrap();
                assert!(start.elapsed() < Duration::from_secs(9));
                assert_eq!(strict(inst, &sol), (stats.n, 0));
                assert_eq!(stats.code, "KE");
                assert_eq!(!stats.period.is_empty(), cell);
                // Only a run with spare time notes the result of the plain solver.
                assert_eq!(stats.n_hpfn > 0, !cell);
            });
        }
    });
}

/// The new builder and the new finishing kinds run only in their own codes.
#[test]
fn codes_of_the_second_study_use_their_own_parts() {
    use Finish::*;
    let inst = small_sheet();
    let cases = [
        ("CR", &["rows"][..], &[Squeeze, Sparrow][..]),
        ("CG", &["band", "left"], &[Squeeze, RelaxAnneal]),
        (
            "CD",
            &["band", "left"],
            &[Squeeze, RelaxAnneal, Anneal, Tempering],
        ),
    ];
    std::thread::scope(|s| {
        for (code, from, kinds) in cases {
            let inst = &inst;
            s.spawn(move || {
                let mut cfg = quick(config(code), 9.);
                cfg["forbid_sparrow"] = json!(false);
                // Leave the overlap to the lanes.
                cfg["hpfn"]["squeeze_max"] = json!(1e-6);
                cfg["cad"]["build_until_s"] = json!(2);
                let start = Instant::now();
                let (sol, stats) = solve(inst, &parse(&cfg).unwrap(), start).unwrap();
                assert!(start.elapsed() < Duration::from_secs(9), "{code}");
                assert_eq!(strict(inst, &sol), (stats.n, 0), "{code}");
                println!("{code}: n={} {:?}", stats.n, stats.attempts);
                assert!(stats.builder_runs > 0, "{code}");
                assert!(stats.strips.iter().all(|s| from.contains(&s.from)));
                assert!(stats.attempts.iter().all(|a| kinds.contains(&a.kind)));
                for kind in &kinds[1..] {
                    assert!(stats.attempts.iter().any(|a| a.kind == *kind), "{code}");
                }
            });
        }
    });
}

/// Spare time starts from the plain solver's result and never loses a set.
/// The deadline leaves more than the 20 s that the CAD core asks for.
#[test]
fn spare_time_keeps_the_solver_result_and_adds_to_it() {
    let inst = small_sheet();
    let run = |cfg: &Value| {
        let start = Instant::now();
        let (sol, stats) = solve(&inst, &parse(cfg).unwrap(), start).unwrap();
        assert_eq!(strict(&inst, &sol), (stats.n, 0));
        assert!(start.elapsed() < Duration::from_secs_f64(cfg["deadline_s"].as_f64().unwrap()));
        stats
    };
    // The plain solver needs about 5 s here, at any deadline.
    let timed = |code: &str| {
        let mut cfg = quick(config(code), 32.);
        for key in ["cell_budget_s", "double_s", "squeeze_s"] {
            cfg["hpfn"][key] = json!(cfg["hpfn"][key].as_f64().unwrap() / 5.);
        }
        cfg
    };
    let plain = run(&timed("HR"));
    let check = |code: &str| {
        let stats = run(&timed(code));
        if code == "HT" {
            assert_eq!((stats.builder_runs, stats.stop_reason), (0, "solve"));
            return;
        }
        assert!(stats.n_tile > 0 && stats.builder_runs > 0, "{code}");
        assert!(stats.n >= stats.n_hpfn, "{code}");
        // Tuned tiles may hold another number of sets.
        match code {
            "TM" => assert_eq!(stats.n_hpfn, 0),
            "TP" | "PE" | "PZ" => assert!(stats.n_hpfn > 0, "{code}"),
            _ => assert_eq!(stats.n_hpfn, plain.n, "{code}"),
        }
        let across = stats.strips.iter().any(|s| s.axis == Axis::Y);
        assert_eq!(across, code == "PY", "{code}");
        let mut heavy = stats.attempts.iter().filter(|a| a.kind != Finish::Squeeze);
        let parts = [Finish::RelaxAnneal, Finish::Anneal, Finish::Tempering];
        match code {
            "PX" => {}
            "PZ" => assert!(heavy.all(|a| parts.contains(&a.kind)), "{code}"),
            _ => assert!(heavy.all(|a| a.kind == Finish::Anneal), "{code}"),
        }
    };
    for group in [&["PA", "PX", "PY", "HT"][..], &["TM", "TP", "PE", "PZ"]] {
        std::thread::scope(|s| {
            for &code in group {
                let check = &check;
                s.spawn(move || check(code));
            }
        });
    }
}

/// Each switch turns on its own branch, on a sheet that takes a few seconds.
#[test]
fn every_code_uses_only_its_own_parts() {
    let inst = small_sheet();
    let run = |id: &str, cfg: &Value| {
        // The Sparrow gate is global, so pure CAD codes run as processes below.
        let mut cfg = quick(cfg.clone(), 9.);
        cfg["forbid_sparrow"] = json!(false);
        let cfg = parse(&cfg).unwrap();
        let start = Instant::now();
        let (sol, stats) = solve(&inst, &cfg, start).unwrap();
        assert!(start.elapsed() < Duration::from_secs(9), "{id}");
        assert_eq!(strict(&inst, &sol), (stats.n, 0), "{id}");
        println!(
            "{id}: n={} runs={} strips={} attempts={} stop={}",
            stats.n,
            stats.builder_runs,
            stats.strips.len(),
            stats.attempts.len(),
            stats.stop_reason
        );
        for a in &stats.attempts {
            assert!(cfg.finish.contains(&a.kind), "{id}: {a:?}");
        }
        for s in &stats.strips {
            let ok = match s.from {
                "hpfn" => cfg.source != Source::Cad,
                "band" => cfg.source != Source::Hpfn && id != "CL",
                _ => cfg.source != Source::Hpfn && id != "CB",
            };
            assert!(ok, "{id}: {s:?}");
        }
        assert_eq!(stats.builder_runs > 0, cfg.source != Source::Hpfn, "{id}");
        assert_eq!(stats.n_tile > 0, cfg.source != Source::Cad, "{id}");
        for kind in [Finish::Anneal, Finish::Sparrow] {
            let used = stats.attempts.iter().any(|a| a.kind == kind);
            let next = stats.attempts.iter().any(|a| a.kind != Finish::Squeeze);
            assert!(
                used || !next || !cfg.finish.contains(&kind),
                "{id}: {kind:?}"
            );
        }
    };
    // As many threads at once in both plans.
    for (plan, at_once) in [(PLAN, 4), (PLAN_4CPU, 8)] {
        for group in configs_of(plan).chunks(at_once) {
            std::thread::scope(|s| {
                for (id, cfg) in group {
                    s.spawn(|| run(id, cfg));
                }
            });
        }
    }
}

#[test]
#[ignore = "child process of the gate test: it must exit with an error"]
fn child_calls_sparrow_behind_the_gate() {
    engine::forbid_sparrow();
    // Tiles go through the lane batch, which catches panics and carries on.
    let opts = Options {
        deadline: 5.,
        cell_budget: Some(1.),
        ..Default::default()
    };
    let _ = solve_hpfn(&small_sheet(), &opts);
}

#[test]
fn a_forbidden_sparrow_call_ends_the_process() {
    let output = Command::new(std::env::current_exe().unwrap())
        .args([
            "--ignored",
            "--exact",
            "child_calls_sparrow_behind_the_gate",
            "--nocapture",
        ])
        .output()
        .unwrap();
    let err = String::from_utf8_lossy(&output.stderr);
    assert_eq!(output.status.code(), Some(SPARROW_EXIT), "{err}");
    assert!(err.contains("forbid_sparrow"), "{err}");
}

struct Folder(PathBuf);

impl Folder {
    fn new(name: &str) -> Self {
        let path = std::env::temp_dir().join(format!("hpfn-exp-{name}-{}", std::process::id()));
        fs::create_dir_all(&path).unwrap();
        Self(path)
    }

    /// Run the command line tool and return its exit code, layout and stats.
    fn run(&self, input: &str, text: &str, cfg: &Value) -> (Option<i32>, String, Value) {
        let path = |name: &str| self.0.join(name);
        let code = cfg["code"].as_str().unwrap_or("bad").to_owned();
        let (out, stats) = (
            format!("{code}-{input}.out"),
            format!("{code}-{input}.stats"),
        );
        fs::write(path(input), text).unwrap();
        fs::write(path(&format!("{code}.cfg")), cfg.to_string()).unwrap();
        let status = Command::new(env!("CARGO_BIN_EXE_hpfn"))
            .current_dir(&self.0)
            .args(["experiment", input, "-o", &out, "--config"])
            .args([&format!("{code}.cfg"), "--stats", &stats])
            .status()
            .unwrap();
        let layout = fs::read_to_string(path(&out)).unwrap_or_default();
        let stats = fs::read_to_string(path(&stats)).unwrap_or("null".into());
        (status.code(), layout, serde_json::from_str(&stats).unwrap())
    }
}

impl Drop for Folder {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn pure_cad_codes_never_call_sparrow() {
    let folder = Folder::new("pure");
    let text = fs::read_to_string("data/train/set_000010.json").unwrap();
    let check = &|code: &str| {
        let cfg = quick(config(code), 14.);
        let (exit, layout, stats) = folder.run(&format!("{code}.json"), &text, &cfg);
        assert_eq!(exit, Some(0), "{code}");
        assert_eq!(stats["sparrow_calls"], 0, "{code}");
        assert_eq!(stats["code"], code);
        let inst = parse_instance(&text).unwrap();
        let report = validate(&inst, &layout, Mode::Strict).unwrap();
        assert_eq!(report.ne, 0, "{code}");
        assert_eq!(stats["n"], report.n_valid, "{code}");
        assert!(stats["builder_runs"].as_u64().unwrap() > 0, "{code}");
    };
    for group in [
        &["CQ", "CA"][..],
        &["CN", "CB"],
        &["CL", "CU"],
        &["CY", "CG"],
        &["CD"],
    ] {
        std::thread::scope(|s| {
            for &code in group {
                s.spawn(move || check(code));
            }
        });
    }
}

#[test]
fn bad_configs_exit_with_an_error_and_write_nothing() {
    let folder = Folder::new("bad");
    let mut cfg = config("CA");
    cfg["extra"] = json!(true);
    let (exit, layout, stats) = folder.run("a.json", "{}", &cfg);
    assert_eq!((exit, layout.as_str(), stats), (Some(1), "", Value::Null));
}

#[test]
fn the_file_name_does_not_change_the_result() {
    // The shelf already reaches the area bound here, so runs are repeatable.
    let text = r#"{"L":100,"W":50,"pieces":[{"id":"s","quantity":1,
        "vertices":[[0,0],[24,0],[24,24],[0,24]]}]}"#;
    let folder = Folder::new("name");
    for code in ["CN", "CA", "MX"] {
        let cfg = quick(config(code), 8.);
        let (exit, first, stats) = folder.run("set_000010.json", text, &cfg);
        assert_eq!((exit, &stats["n"]), (Some(0), &json!(8)), "{code}");
        let (exit, second, _) = folder.run("anything else.txt", text, &cfg);
        assert_eq!((exit, first), (Some(0), second), "{code}");
    }
}

#[test]
fn a_piece_wider_than_the_sheet_gives_an_empty_layout() {
    let inst = parse_instance(
        r#"{"L":6000,"W":1500,"pieces":[
            {"id":"big","quantity":1,"vertices":[[0,0],[1700,0],[1700,1600],[0,1600]]},
            {"id":"small","quantity":2,"vertices":[[0,0],[90,0],[90,60]]}]}"#,
    )
    .unwrap();
    for code in ["CN", "CQ", "CS", "MA", "CY"] {
        let mut cfg = quick(config(code), 12.);
        cfg["forbid_sparrow"] = json!(false);
        let start = Instant::now();
        let (sol, stats) = solve(&inst, &parse(&cfg).unwrap(), start).unwrap();
        assert!(start.elapsed() < Duration::from_secs(12), "{code}");
        assert!(sol.placements.is_empty(), "{code}");
        assert_eq!(
            emit(&inst, &sol).replace([' ', '\n'], ""),
            r#"{"placements":[]}"#
        );
        assert_eq!(stats.n, 0, "{code}");
    }
}

/// Starting the clock in the past ends the run inside a chosen stage.
#[test]
fn a_timeout_in_any_stage_returns_a_valid_layout_in_time() {
    let inst = read_instance("data/train/set_000010.json").unwrap();
    // Seconds already spent, chosen around the limits of each code.
    let cases = [
        ("CA", 109.),
        ("CA", 108.2),
        ("CA", 99.5),
        ("CX", 98.),
        ("CN", 99.),
        ("CQ", 107.),
        ("HX", 107.),
        ("HS", 104.),
        ("MX", 98.),
        ("MQ", 105.),
        ("PA", 80.),
        ("PX", 84.),
        ("PY", 80.),
        ("CY", 97.),
        ("CY", 108.),
        ("CR", 97.),
        ("CR", 108.),
        ("CG", 97.),
        ("CD", 97.),
        ("CD", 108.),
        ("TM", 98.),
        ("TP", 80.),
        ("PE", 80.),
        ("PZ", 80.),
        ("PZ", 97.),
    ];
    for group in cases.chunks(5) {
        std::thread::scope(|s| {
            for &(code, spent) in group {
                let inst = &inst;
                s.spawn(move || {
                    let mut cfg = config(code);
                    cfg["forbid_sparrow"] = json!(false);
                    let start = Instant::now() - Duration::from_secs_f64(spent);
                    let (sol, stats) = solve(inst, &parse(&cfg).unwrap(), start).unwrap();
                    let used = start.elapsed().as_secs_f64();
                    println!("{code} from {spent} s: n={} at {used:.2} s", stats.n);
                    assert!(used < 110., "{code} from {spent}: {used}");
                    assert_eq!(strict(inst, &sol), (stats.n, 0), "{code}");
                    assert!(stats.n >= stats.n_shelf && stats.n_shelf > 0, "{code}");
                });
            }
        });
    }
    // Short budgets cut the later stages at arbitrary points.
    for deadline in [3., 6., 14.] {
        std::thread::scope(|s| {
            for code in ["CA", "HA", "MX", "CS"] {
                let inst = &inst;
                s.spawn(move || {
                    let mut cfg = quick(config(code), deadline);
                    cfg["forbid_sparrow"] = json!(false);
                    let start = Instant::now();
                    let (sol, stats) = solve(inst, &parse(&cfg).unwrap(), start).unwrap();
                    let used = start.elapsed().as_secs_f64();
                    assert!(used < deadline, "{code} in {deadline}: {used}");
                    assert_eq!(strict(inst, &sol), (stats.n, 0), "{code}");
                });
            }
        });
    }
}

/// Bricks in rows with gaps of 1.002 mm, less than Sparrow asks for.
fn bricks() -> (Instance, Vec<Placement>, f64) {
    let inst = parse_instance(
        r#"{"L":1000,"W":400,"pieces":[
            {"id":"a","quantity":4,"vertices":[[0,0],[120,0],[120,60],[0,60]]}]}"#,
    )
    .unwrap();
    let mut placements = Vec::new();
    for i in 0..48 {
        let (column, row) = (i / 6, i % 6);
        placements.push(Placement {
            type_idx: 0,
            set_id: i / 4 + 1,
            theta: 0.,
            tx: f64::from(column) * 121.002,
            ty: 2. + f64::from(row) * 61.002,
        });
    }
    (inst, placements, 8. * 121.002 - 1.002)
}

#[test]
fn compaction_keeps_a_warm_strip_with_small_gaps() {
    let (inst, warm, length) = bricks();
    let dropped = engine::warm_dropped();
    // Not reachable: the rows are full. The answer is the repaired seed.
    let job = StripJob {
        n_sets: 12,
        explore_secs: 4.,
        compress_secs: 0.,
        target_length: Some(length - 40.),
        warm_start: Some(warm.clone()),
        ..Default::default()
    };
    let result = compact_strip(&inst, &job).unwrap();
    assert_eq!(engine::warm_dropped(), dropped);
    assert!(result.length < length * 1.0015, "{}", result.length);
    let sol = Solution {
        placements: result.placements,
    };
    assert_eq!(strict(&inst, &sol), (12, 0));
    // Rows have free height but no free length, so columns stay in place.
    let center = |p: &Placement| rotate([60., 30.], p.theta.sin_cos())[0] + p.tx;
    for p in &sol.placements {
        let near = warm
            .iter()
            .map(|q| (center(p) - center(q)).abs())
            .fold(f64::INFINITY, f64::min);
        assert!(near < 5., "moved by {near}");
    }

    // A target within reach is met.
    let job = StripJob {
        target_length: Some(length + 1.),
        ..job
    };
    assert!(compact_strip(&inst, &job).unwrap().length <= length + 1.);
}

#[test]
fn tiny_turns_keep_edge_touching_pieces_valid() {
    let inst = parse_instance(
        r#"{"L":1003,"W":203,"pieces":[
            {"id":"a","quantity":1,"vertices":[[0,0],[500,0],[500,100],[0,100]]},
            {"id":"b","quantity":1,"vertices":[[0,0],[500,0],[500,100],[0,100]]}]}"#,
    )
    .unwrap();
    let mut placements = Vec::new();
    for (i, (tx, ty)) in [(0., 0.), (503., 0.), (0., 103.), (503., 103.)]
        .into_iter()
        .enumerate()
    {
        placements.push(Placement {
            type_idx: i % 2,
            set_id: i as u32 / 2 + 1,
            theta: 0.,
            tx,
            ty,
        });
    }
    let sol = Solution { placements };
    assert_eq!(strict(&inst, &sol), (2, 0));
    for angle in [1e-8, 1e-7] {
        let turned = turn_pieces(&inst, &sol, angle);
        assert_eq!(strict(&inst, &turned), (2, 0), "{angle}");
        let mut angles: Vec<_> = turned.placements.iter().map(|p| p.theta).collect();
        angles.sort_by(f64::total_cmp);
        assert!(angles.windows(2).all(|w| w[1] > w[0]));
        for p in &turned.placements {
            let t = &inst.types[p.type_idx];
            let b = Bounds::of(t.verts.iter().map(|&v| {
                let [x, y] = rotate(v, p.theta.sin_cos());
                [x + p.tx, y + p.ty]
            }));
            assert!(b.lo[0] >= -1e-9 && b.hi[0] <= inst.l + 1e-9);
            assert!(b.lo[1] >= -1e-9 && b.hi[1] <= inst.w + 1e-9);
        }
    }
}
