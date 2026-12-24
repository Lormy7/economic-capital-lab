//! Deterministic cash-flow and valuation engine. No reference-output lookups.
use chrono::{Datelike, Duration, NaiveDate};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};
use std::io::{self, BufRead, Write};

type Date = NaiveDate;
type Result<T> = std::result::Result<T, String>;

fn text<'a>(v: &'a Value, key: &str, fallback: &'a str) -> &'a str {
    v.get(key)
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .unwrap_or(fallback)
}
fn number(v: &Value, key: &str, fallback: f64) -> f64 {
    v.get(key)
        .and_then(|x| {
            x.as_f64()
                .or_else(|| x.as_str()?.replace(',', ".").parse().ok())
        })
        .unwrap_or(fallback)
}
fn optional_number(v: &Value, key: &str) -> Option<f64> {
    v.get(key).and_then(|x| {
        x.as_f64()
            .or_else(|| x.as_str()?.replace(',', ".").parse().ok())
    })
}
fn date(s: &str) -> Result<Date> {
    for pattern in ["%Y-%m-%d", "%d.%m.%Y"] {
        if let Ok(d) = Date::parse_from_str(s.get(..10).unwrap_or(s), pattern) {
            return Ok(d);
        }
    }
    Err(format!("Некорректная дата: {s}"))
}
fn field_date(v: &Value, key: &str, fallback: Date) -> Date {
    v.get(key)
        .and_then(Value::as_str)
        .and_then(|x| date(x).ok())
        .unwrap_or(fallback)
}
fn end_of_month(y: i32, m: u32) -> Date {
    let (ny, nm) = if m == 12 { (y + 1, 1) } else { (y, m + 1) };
    Date::from_ymd_opt(ny, nm, 1).unwrap() - Duration::days(1)
}
fn add_months(d: Date, months: i32, day_num: i32) -> Date {
    let idx = d.year() * 12 + d.month0() as i32 + months;
    let y = idx.div_euclid(12);
    let m = idx.rem_euclid(12) as u32 + 1;
    let last = end_of_month(y, m);
    let n = if day_num == -1 {
        last.day()
    } else if day_num > 0 {
        day_num as u32
    } else {
        d.day()
    };
    Date::from_ymd_opt(y, m, n.min(last.day())).unwrap()
}
fn period(code: &str) -> Result<(i32, char)> {
    if code == "ENDDATE" {
        return Ok((0, 'E'));
    }
    if code.len() < 2 {
        return Err(format!("Неизвестный период: {code}"));
    }
    let n: i32 = code[..code.len() - 1]
        .parse()
        .map_err(|_| format!("Неизвестный период: {code}"))?;
    let unit = code.chars().last().unwrap();
    if n <= 0 || !['D', 'W', 'M', 'Y'].contains(&unit) {
        return Err(format!("Неизвестный период: {code}"));
    }
    Ok((n, unit))
}
fn shift(d: Date, code: &str) -> Date {
    if code.is_empty() || code == "0" {
        return d;
    }
    let sign = if code.starts_with('-') { -1 } else { 1 };
    let c = code.trim_start_matches(['-', '+']);
    match period(c) {
        Ok((n, 'M')) => add_months(d, sign * n, 0),
        Ok((n, 'Y')) => add_months(d, sign * n * 12, 0),
        Ok((n, 'W')) => d + Duration::days((sign * n * 7) as i64),
        Ok((n, 'D')) => d + Duration::days((sign * n) as i64),
        _ => d,
    }
}
fn schedule(start: Date, code: &str, day_num: i32, until: Date) -> Result<Vec<Date>> {
    let (n, unit) = period(code)?;
    if unit == 'E' {
        return Ok(vec![until]);
    }
    let mut out = Vec::new();
    for k in 0..50000 {
        let d = match unit {
            'D' => start + Duration::days((k * n) as i64),
            'W' => start + Duration::days((k * n * 7) as i64),
            'M' => add_months(start, k * n, day_num),
            'Y' => add_months(start, k * n * 12, day_num),
            _ => unreachable!(),
        };
        if d > until {
            break;
        }
        if d >= start {
            out.push(d);
        }
    }
    Ok(out)
}
fn fraction(a: Date, b: Date, basis: &str) -> f64 {
    if b < a {
        return -fraction(b, a, basis);
    }
    if basis == "ACT/360" {
        return (b - a).num_days() as f64 / 360.0;
    }
    if basis == "ACT/365" {
        return (b - a).num_days() as f64 / 365.0;
    }
    let mut t = a;
    let mut total = 0.0;
    while t < b {
        let jan = Date::from_ymd_opt(t.year(), 1, 1).unwrap();
        let next = Date::from_ymd_opt(t.year() + 1, 1, 1).unwrap();
        let end = b.min(next);
        total += (end - t).num_days() as f64 / (next - jan).num_days() as f64;
        t = end;
    }
    total
}
fn cents(x: f64) -> f64 {
    (x * 100.0).round() / 100.0
}
fn payment(p: f64, r: f64, n: usize) -> f64 {
    if n == 0 {
        return p;
    }
    if r.abs() < 1e-12 {
        return p / n as f64;
    }
    p * r / (1.0 - (1.0 + r).powf(-(n as f64)))
}

#[derive(Clone, Deserialize, Serialize)]
struct Fixing {
    date: Date,
    rate: f64,
}
#[derive(Clone, Deserialize, Serialize)]
struct Node {
    tenor: f64,
    rate: f64,
}
#[derive(Clone, Deserialize, Serialize)]
struct Bucket {
    end: f64,
    factor: f64,
}
#[derive(Clone, Deserialize, Serialize)]
struct Scenario {
    id: String,
    #[serde(default)]
    name: String,
    nodes: Vec<Node>,
    #[serde(default)]
    buckets: Vec<Bucket>,
    #[serde(default = "one")]
    cpr_multiplier: f64,
}
fn one() -> f64 {
    1.0
}
fn rate_at(nodes: &[Node], t: f64) -> f64 {
    if t <= nodes[0].tenor {
        return nodes[0].rate;
    }
    for pair in nodes.windows(2) {
        let (a, b) = (&pair[0], &pair[1]);
        if t <= b.tenor {
            return a.rate + (b.rate - a.rate) * (t - a.tenor) / (b.tenor - a.tenor);
        }
    }
    nodes.last().unwrap().rate
}
fn df(nodes: &[Node], t: f64) -> f64 {
    (-rate_at(nodes, t) * t.max(0.0)).exp()
}
fn scenario_df(s: &Scenario, t: f64) -> f64 {
    if !s.buckets.is_empty() {
        return s
            .buckets
            .iter()
            .find(|b| t <= b.end + 1e-10)
            .unwrap_or_else(|| s.buckets.last().unwrap())
            .factor;
    }
    df(&s.nodes, t)
}

#[derive(Clone, Deserialize)]
struct Settings {
    #[serde(default = "default_projection")]
    projection: String,
    #[serde(default = "default_discount")]
    floating_discount: String,
    #[serde(default = "default_annuity")]
    annuity: String,
    #[serde(default = "default_horizon")]
    nii_months: i32,
    #[serde(default)]
    detail: bool,
    #[serde(default)]
    parallelism: usize,
}
fn default_projection() -> String {
    "last_known".into()
}
fn default_discount() -> String {
    "base".into()
}
fn default_annuity() -> String {
    "monthly".into()
}
fn default_horizon() -> i32 {
    12
}
impl Default for Settings {
    fn default() -> Self {
        Self {
            projection: default_projection(),
            floating_discount: default_discount(),
            annuity: default_annuity(),
            nii_months: 12,
            detail: false,
            parallelism: 1,
        }
    }
}
#[derive(Deserialize)]
struct Request {
    #[serde(default)]
    action: String,
    as_of: Date,
    trades: Vec<Value>,
    scenarios: Vec<Scenario>,
    #[serde(default)]
    fixings: Vec<Fixing>,
    #[serde(default)]
    indicator_curve: Vec<Node>,
    #[serde(default)]
    settings: Settings,
}

#[derive(Clone, Serialize)]
struct Flow {
    deal_id: String,
    date: Date,
    kind: String,
    days: i64,
    basis: String,
    year_fraction: f64,
    opening: f64,
    principal: f64,
    interest: f64,
    prepayment: f64,
    subsidy: f64,
    balance: f64,
    rate: f64,
    total: f64,
    df: f64,
    pv: f64,
}
#[derive(Clone, Serialize)]
struct DealResult {
    id: String,
    npv: f64,
    nii: f64,
    balance: f64,
    principal: f64,
    flows: Vec<Flow>,
    warnings: Vec<String>,
}
#[derive(Default, Clone)]
struct Event {
    interest: bool,
    principal: Option<f64>,
    subsidy: bool,
    repricing: bool,
    sub_repricing: bool,
    final_event: bool,
    prepay: bool,
}

fn explicit(s: &str, amounts: bool) -> Result<Vec<(Date, f64)>> {
    let mut out = Vec::new();
    for token in s.split_whitespace() {
        if amounts {
            let (d, a) = token
                .split_once(',')
                .ok_or_else(|| format!("Неверная запись графика: {token}"))?;
            let amt = a
                .parse::<f64>()
                .map_err(|_| format!("Неверная сумма: {token}"))?;
            if !amt.is_finite() {
                return Err("Нечисловая сумма в графике".into());
            }
            out.push((date(d)?, amt));
        } else {
            out.push((date(token)?, 0.0));
        }
    }
    Ok(out)
}
fn rule(
    tr: &Value,
    prefix: &str,
    fallback_start: Date,
    fallback_period: &str,
    maturity: Date,
) -> Result<Vec<Date>> {
    let start = field_date(tr, &format!("{prefix}_start_dttm"), fallback_start);
    let code = text(tr, &format!("{prefix}_period_cd"), fallback_period);
    let day_num = number(tr, &format!("{prefix}_day_num"), 0.0) as i32;
    schedule(start, code, day_num, maturity)
}
fn indicator(req: &Request, observation: Date, as_of: Date) -> Result<f64> {
    if req.settings.projection == "indicator_curve"
        && observation > as_of
        && !req.indicator_curve.is_empty()
    {
        return Ok(rate_at(
            &req.indicator_curve,
            fraction(as_of, observation, "ACT/365"),
        ));
    }
    // Future observations are clamped to as_of: never use future historical values.
    let cutoff = observation.min(as_of);
    req.fixings
        .iter()
        .filter(|x| x.date <= cutoff)
        .max_by_key(|x| x.date)
        .map(|x| x.rate)
        .ok_or_else(|| format!("Нет значения ключевой ставки на {cutoff} или ранее"))
}
fn bounded_rate(tr: &Value, prefix: &str, value: f64) -> Result<f64> {
    let cap = optional_number(tr, &format!("{prefix}cap_limit_interest_rate"));
    let floor = optional_number(tr, &format!("{prefix}floor_limit_interest_rate"));
    if let (Some(lo), Some(hi)) = (floor, cap) {
        if lo > hi {
            return Err("Нижняя граница ставки выше верхней".into());
        }
    }
    Ok(value.max(floor.unwrap_or(-10.0)).min(cap.unwrap_or(10.0)))
}
fn coupon(tr: &Value, req: &Request, d: Date, sub: bool) -> Result<f64> {
    let p = if sub { "sub_" } else { "" };
    let rt = text(
        tr,
        if sub {
            "sub_rate_type_cd"
        } else {
            "rate_type_cd"
        },
        "FIXED",
    );
    let margin = number(
        tr,
        if sub {
            "sub_interest_rate"
        } else {
            "interest_rate"
        },
        0.0,
    );
    if rt == "FIXED" {
        return bounded_rate(tr, p, margin);
    }
    let lag = text(
        tr,
        if sub {
            "sub_indicator_lag_cd"
        } else {
            "indicator_lag_cd"
        },
        "",
    );
    let observation = shift(d, lag);
    let coeff = number(
        tr,
        if sub {
            "sub_coeff_index"
        } else {
            "coeff_index"
        },
        1.0,
    );
    if coeff == 0.0 {
        return bounded_rate(tr, p, margin);
    }
    let indicator_name = text(
        tr,
        if sub {
            "sub_float_indicator"
        } else {
            "base_indicator"
        },
        "CBKEY1M",
    );
    if req.settings.projection == "last_known" && indicator_name != "CBKEY1M" {
        return Err(format!(
            "Для индикатора {indicator_name} нужна отдельная история/прогноз; история КС относится только к CBKEY1M"
        ));
    }
    bounded_rate(
        tr,
        p,
        margin + coeff * indicator(req, observation, req.as_of)?,
    )
}

fn calculate(tr: &Value, req: &Request, scenario: &Scenario) -> Result<DealResult> {
    let id = tr
        .get("deal_id")
        .map(|x| {
            x.as_str()
                .map(String::from)
                .unwrap_or_else(|| x.to_string())
        })
        .unwrap_or_default();
    if id.trim().is_empty() {
        return Err("Пустой номер сделки".into());
    }
    let signed_p = number(tr, "current_principal_amt", f64::NAN);
    let mut balance = signed_p.abs();
    if !balance.is_finite() || balance > 1e14 {
        return Err(format!("{id}: неверный остаток"));
    }
    let sign = if signed_p < 0.0 { -1.0 } else { 1.0 };
    let maturity = date(text(tr, "maturity_dttm", ""))?;
    let start = date(text(tr, "deal_dttm", ""))?;
    if maturity <= start {
        return Err(format!("{id}: погашение раньше начала сделки"));
    }
    if (maturity - req.as_of).num_days() > 36525 {
        return Err(format!("{id}: срок больше100лет"));
    }
    let basis = text(tr, "day_convention_cd", "ACT/365");
    if !["ACT/360", "ACT/365", "ACT/ACT", "ACT/ACT ISDA"].contains(&basis) {
        return Err(format!("{id}: неизвестная база {basis}"));
    }
    let payment_type = text(tr, "discriminator", "SIMPLE");
    if !["ANN", "RGM", "SIMPLE"].contains(&payment_type) {
        return Err(format!("{id}: неизвестный тип {payment_type}"));
    }
    if text(tr, "currency_id", "RUB") != "RUB" {
        return Err(format!(
            "{id}: для USD нужна отдельная кривая и конвертация; учебный расчёт поддерживает RUB"
        ));
    }
    if balance < 0.005 || maturity <= req.as_of {
        return Ok(DealResult {
            id,
            npv: 0.0,
            nii: 0.0,
            balance,
            principal: signed_p,
            flows: vec![],
            warnings: vec!["Сделка погашена на дату оценки".into()],
        });
    }
    let is_float = text(tr, "rate_type_cd", "FIXED") == "FLOAT";
    let p_code = text(tr, "regular_payment_rule_period_cd", "ENDDATE");
    let i_code = text(
        tr,
        "interest_payment_rule_period_cd",
        if p_code != "ENDDATE" {
            p_code
        } else {
            "ENDDATE"
        },
    );
    let p_start = field_date(tr, "regular_payment_rule_start_dttm", start);
    let i_start = field_date(tr, "interest_payment_rule_start_dttm", p_start);
    let mut i_dates = if !text(tr, "interest_payment", "").is_empty() {
        explicit(text(tr, "interest_payment", ""), false)?
            .iter()
            .map(|x| x.0)
            .collect()
    } else {
        rule(tr, "interest_payment_rule", i_start, i_code, maturity)?
    };
    // Course convention: a regular instalment in the maturity month is replaced
    // by the closing payment. Explicit supplied schedules remain authoritative.
    if text(tr, "interest_payment", "").is_empty() {
        i_dates.retain(|d| {
            d.year() != maturity.year() || d.month() != maturity.month() || *d == maturity
        });
    }
    if !i_dates.contains(&maturity) {
        i_dates.push(maturity);
    }
    i_dates.sort();
    i_dates.dedup();
    let p_explicit = explicit(text(tr, "principal_payment", ""), true)?;
    let mut p_dates = if p_explicit.is_empty() {
        rule(tr, "regular_payment_rule", p_start, p_code, maturity)?
    } else {
        p_explicit.iter().map(|x| x.0).collect()
    };
    if p_explicit.is_empty() {
        p_dates.retain(|d| {
            d.year() != maturity.year() || d.month() != maturity.month() || *d == maturity
        });
    }
    if !p_dates.contains(&maturity) {
        p_dates.push(maturity);
    }
    p_dates.sort();
    p_dates.dedup();
    let coupon_start = i_dates
        .iter()
        .filter(|d| **d <= req.as_of)
        .max()
        .copied()
        .unwrap_or(i_start)
        .max(start);
    let mut events: BTreeMap<Date, Event> = BTreeMap::new();
    for d in i_dates.iter().filter(|d| **d > req.as_of) {
        events.entry(*d).or_default().interest = true;
    }
    for d in p_dates.iter().filter(|d| **d > req.as_of) {
        let specified: Vec<f64> = p_explicit
            .iter()
            .filter(|x| x.0 == *d)
            .map(|x| x.1.abs())
            .collect();
        events.entry(*d).or_default().principal = Some(if specified.is_empty() {
            -1.0
        } else {
            specified.iter().sum()
        });
    }
    events.entry(maturity).or_default().final_event = true;
    if is_float {
        let rc = text(
            tr,
            "repricing_rule_period_cd",
            if p_code != "ENDDATE" { p_code } else { "1M" },
        );
        for d in rule(tr, "repricing_rule", start, rc, maturity)?
            .iter()
            .filter(|d| **d > req.as_of)
        {
            events.entry(*d).or_default().repricing = true;
        }
    }
    for (d, _) in explicit(text(tr, "repricing_dttm_rate_schedule_fixed", ""), true)? {
        if d > req.as_of && d <= maturity {
            events.entry(d).or_default().repricing = true;
        }
    }
    let has_sub = !text(tr, "sub_rate_type_cd", "").is_empty();
    let sub_start = field_date(tr, "sub_payment_rule_start_dttm", start);
    let mut sub_accrual_start = req.as_of;
    if has_sub {
        let subs = rule(tr, "sub_payment_rule", sub_start, i_code, maturity)?;
        sub_accrual_start = subs
            .iter()
            .filter(|d| **d <= req.as_of)
            .max()
            .copied()
            .unwrap_or(sub_start)
            .max(start);
        for d in subs.into_iter().filter(|d| *d > req.as_of) {
            events.entry(d).or_default().subsidy = true;
        }
        events.entry(maturity).or_default().subsidy = true;
        if text(tr, "sub_rate_type_cd", "FIXED") == "FLOAT" {
            for d in rule(tr, "sub_repricing_rule", sub_start, "1M", maturity)?
                .iter()
                .filter(|d| **d > req.as_of)
            {
                events.entry(*d).or_default().sub_repricing = true;
            }
        }
    }
    let cpr = number(tr, "cpr", 0.0);
    if !(0.0..=1.0).contains(&cpr) {
        return Err(format!("{id}: CPR должен быть от0до1"));
    }
    let cpr = (cpr * scenario.cpr_multiplier).clamp(0.0, 1.0);
    let mut prepay_prev = req.as_of;
    if cpr > 0.0 {
        let day = if req.as_of == end_of_month(req.as_of.year(), req.as_of.month()) {
            -1
        } else {
            0
        };
        let mut k = 1;
        loop {
            let d = add_months(req.as_of, k, day);
            if d >= maturity {
                break;
            }
            events.entry(d).or_default().prepay = true;
            k += 1;
        }
    }
    let n = p_dates.iter().filter(|d| **d > req.as_of).count().max(1);
    let reset_date = if is_float {
        rule(
            tr,
            "repricing_rule",
            start,
            if p_code != "ENDDATE" { p_code } else { "1M" },
            maturity,
        )?
        .into_iter()
        .filter(|d| *d <= req.as_of)
        .max()
        .unwrap_or(req.as_of)
    } else {
        req.as_of
    };
    let mut current_rate = if is_float {
        if optional_number(tr, "current_period_interest_rate").is_some()
            || optional_number(tr, "current_period_base_indicator_rate").is_some()
        {
            bounded_rate(
                tr,
                "",
                number(
                    tr,
                    "current_period_interest_rate",
                    number(tr, "interest_rate", 0.0),
                ) + number(tr, "coeff_index", 1.0)
                    * number(tr, "current_period_base_indicator_rate", 0.0),
            )?
        } else if let Some(base) = optional_number(tr, "base_indicator_rate") {
            bounded_rate(
                tr,
                "",
                number(tr, "interest_rate", 0.0) + number(tr, "coeff_index", 1.0) * base,
            )?
        } else {
            coupon(tr, req, reset_date, false)?
        }
    } else {
        bounded_rate(
            tr,
            "",
            number(
                tr,
                "current_period_interest_rate",
                number(tr, "interest_rate", 0.0),
            ),
        )?
    };
    if !current_rate.is_finite() || current_rate.abs() > 10.0 {
        return Err(format!("{id}: некорректная ставка"));
    }
    let mut sub_rate = if has_sub {
        coupon(tr, req, req.as_of, true)?
    } else {
        0.0
    };
    let freq = period(p_code).unwrap_or((1, 'M'));
    let months = match freq.1 {
        'Y' => freq.0 * 12,
        'M' => freq.0,
        _ => 1,
    };
    let annuity_method = text(tr, "annuity_method", &req.settings.annuity);
    let configured_payment = number(tr, "payment", 0.0);
    let mut annuity = if configured_payment > 0.0 {
        configured_payment
    } else if annuity_method == "actual" {
        let mut prev = coupon_start;
        let mut product = 1.0;
        let mut denominator = 0.0;
        for d in p_dates.iter().filter(|d| **d > req.as_of) {
            product /= 1.0 + current_rate * fraction(prev, *d, basis);
            denominator += product;
            prev = *d;
        }
        cents(balance / denominator.max(1e-12))
    } else {
        // Teacher reference uses nominal monthly PMT, truncated to cents.
        (payment(balance, current_rate * months as f64 / 12.0, n) * 100.0).floor() / 100.0
    };
    let equal = cents(balance / n.max(1) as f64);
    let capitalize = number(tr, "capitalization_flg", 0.0) == 1.0;
    let mut warnings: Vec<String> = Vec::new();
    if !text(tr, "behavior_model_params", "").is_empty() && cpr == 0.0 {
        warnings.push("Есть behavior_model_params без явного CPR: параметры внешней модели поведения не интерпретируются как CPR".into());
    }
    let mut cursor = coupon_start.min(sub_accrual_start).min(req.as_of);
    let mut accrued = number(tr, "accrued_interest", 0.0).abs();
    // accrued_interest denotes accrual up to as_of; do not accrue it twice.
    let interest_origin = if optional_number(tr, "accrued_interest").is_some() {
        req.as_of
    } else {
        coupon_start
    };
    let mut sub_accrued = 0.0;
    let mut nii = 0.0;
    let nii_end = add_months(req.as_of, req.settings.nii_months, 0);
    let mut rows = Vec::new();
    let mut last_interest = coupon_start;
    let discount_scenario = if is_float && req.settings.floating_discount == "base" {
        &req.scenarios[0]
    } else {
        scenario
    };
    for (d, e) in events {
        if balance < 0.005 {
            break;
        }
        if d > maturity {
            continue;
        }
        let opening = balance;
        let a = cursor.max(interest_origin);
        if d > a {
            accrued += balance * current_rate * fraction(a, d, basis);
        }
        let sa = cursor.max(sub_accrual_start);
        if has_sub && d > sa {
            sub_accrued += balance * sub_rate * fraction(sa, d, basis);
        }
        let na = cursor.max(req.as_of).max(start);
        let nb = d.min(nii_end);
        if nb > na {
            nii += sign * balance * current_rate * fraction(na, nb, basis);
        }
        if has_sub && nb > na.max(sub_start) {
            nii += sign * balance * sub_rate * fraction(na.max(sub_start), nb, basis);
        }
        cursor = d;
        let days = (d - last_interest).num_days();
        let mut interest = 0.0;
        let mut principal = 0.0;
        let mut subsidy = 0.0;
        let mut prepay = 0.0;
        let mut kind = String::new();
        if e.interest {
            interest = cents(accrued);
            accrued = 0.0;
            kind = "payment".into();
            last_interest = d;
            if capitalize {
                principal -= interest;
                balance += interest;
                kind = "capitalization".into();
            }
        }
        if let Some(amount) = e.principal {
            let p = if amount >= 0.0 {
                amount
            } else if p_code == "ENDDATE" || payment_type == "SIMPLE" {
                if d == maturity { balance } else { 0.0 }
            } else if payment_type == "RGM" {
                equal
            } else {
                let i = if e.interest { interest } else { cents(accrued) };
                if annuity < i - 0.01 && configured_payment > 0.0 && !capitalize {
                    return Err(format!(
                        "{id}: плановый платёж меньше процентов; нужна капитализация или изменение платежа"
                    ));
                }
                if annuity < i - 0.01 && warnings.iter().all(|w| !w.starts_with("Проценты выше"))
                {
                    warnings.push("Проценты выше расчётного аннуитета: в этом периоде платятся проценты, погашение тела равно нулю".into());
                }
                (annuity - i).max(0.0)
            };
            let p = cents(p.min(balance));
            principal += p;
            balance = cents(balance - p);
            if kind.is_empty() {
                kind = "principal".into();
            }
        }
        if e.prepay && balance > 0.0 {
            let dt = fraction(prepay_prev, d, "ACT/365");
            prepay = cents(balance * (1.0 - (1.0 - cpr).powf(dt)));
            balance = cents(balance - prepay);
            prepay_prev = d;
            kind = "prepayment".into();
        }
        if e.subsidy {
            subsidy = cents(sub_accrued);
            sub_accrued = 0.0;
            if kind.is_empty() {
                kind = "subsidy".into();
            }
        }
        if e.final_event {
            principal += balance;
            balance = 0.0;
            if accrued.abs() > 0.005 {
                interest += cents(accrued);
                accrued = 0.0;
            }
            kind = "maturity".into();
        }
        if !kind.is_empty() {
            let total = sign * (principal + interest + prepay + subsidy);
            let factor = scenario_df(discount_scenario, fraction(req.as_of, d, "ACT/365"));
            rows.push(Flow {
                deal_id: id.clone(),
                date: d,
                kind,
                days,
                basis: basis.into(),
                year_fraction: fraction(d - Duration::days(days), d, basis),
                opening: sign * opening,
                principal: sign * principal,
                interest: sign * interest,
                prepayment: sign * prepay,
                subsidy: sign * subsidy,
                balance: sign * balance,
                rate: current_rate,
                total,
                df: factor,
                pv: total * factor,
            });
        }
        if e.repricing && balance > 0.0 {
            current_rate = coupon(tr, req, d, false)?;
            for (fd, fr) in explicit(text(tr, "repricing_dttm_rate_schedule_fixed", ""), true)? {
                if fd == d {
                    current_rate = fr;
                }
            }
            if payment_type == "ANN" && configured_payment == 0.0 {
                let left = p_dates.iter().filter(|x| **x > d).count();
                annuity = (payment(balance, current_rate * months as f64 / 12.0, left.max(1))
                    * 100.0)
                    .floor()
                    / 100.0;
            }
        }
        if e.sub_repricing && balance > 0.0 {
            sub_rate = coupon(tr, req, d, true)?;
        }
    }
    let npv: f64 = rows.iter().map(|x| x.pv).sum();
    if !npv.is_finite() || !nii.is_finite() {
        return Err(format!("{id}: расчёт дал нечисловое значение"));
    }
    Ok(DealResult {
        id,
        npv,
        nii,
        balance: sign * balance,
        principal: signed_p,
        flows: rows,
        warnings,
    })
}

fn run(req: &Request) -> Result<Value> {
    if req.trades.len() > 10000 {
        return Err("Предел учебного прототипа:10000сделок в одном срезе".into());
    }
    if !["last_known", "indicator_curve"].contains(&req.settings.projection.as_str()) {
        return Err("Неизвестный режим плавающей ставки".into());
    }
    if req.settings.projection == "indicator_curve"
        && req.trades.iter().any(|t| {
            text(t, "rate_type_cd", "FIXED") == "FLOAT"
                || text(t, "sub_rate_type_cd", "") == "FLOAT"
        })
    {
        if req.indicator_curve.len() < 2
            || req
                .indicator_curve
                .iter()
                .any(|n| !n.rate.is_finite() || !n.tenor.is_finite() || n.tenor <= 0.0)
            || req
                .indicator_curve
                .windows(2)
                .any(|p| p[0].tenor >= p[1].tenor)
        {
            return Err("Для режима прогнозной ставки привяжите корректную кривую индикатора к каждому срезу".into());
        }
    }
    if req.scenarios.is_empty() {
        return Err("Не переданы кривые".into());
    }
    if req.scenarios[0].id != "base" {
        return Err("Первым сценарием должен быть base".into());
    }
    let scenario_ids: BTreeSet<_> = req.scenarios.iter().map(|s| &s.id).collect();
    if scenario_ids.len() != req.scenarios.len() {
        return Err("Идентификаторы сценариев должны различаться".into());
    }
    if req.settings.nii_months < 1 || req.settings.nii_months > 120 {
        return Err("Горизонт NII:1–120месяцев".into());
    }
    let mut ids = BTreeSet::new();
    for t in &req.trades {
        let id = t["deal_id"].to_string();
        if !ids.insert(id) {
            return Err("Повторный номер сделки".into());
        }
    }
    for s in &req.scenarios {
        if s.nodes.len() < 2
            || s.nodes.iter().any(|n| {
                !n.rate.is_finite() || n.rate.abs() > 10.0 || !n.tenor.is_finite() || n.tenor <= 0.0
            })
            || s.nodes.windows(2).any(|p| p[0].tenor >= p[1].tenor)
        {
            return Err(format!("{}: проверьте узлы кривой", s.id));
        }
        if !s.cpr_multiplier.is_finite()
            || s.cpr_multiplier < 0.0
            || s.buckets.iter().any(|b| {
                !b.end.is_finite() || !b.factor.is_finite() || b.end <= 0.0 || b.factor <= 0.0
            })
            || s.buckets.windows(2).any(|p| p[0].end >= p[1].end)
        {
            return Err(format!("{}: проверьте DF корзин и множитель CPR", s.id));
        }
    }
    let mut totals = Vec::new();
    let mut details = Vec::new();
    let mut errors = Vec::new();
    let mut base_results: Vec<Option<DealResult>> = vec![None; req.trades.len()];
    for (si, s) in req.scenarios.iter().enumerate() {
        let threads = req
            .settings
            .parallelism
            .clamp(1, 8)
            .min(req.trades.len().max(1));
        let results: Vec<Result<DealResult>> =
            if si > 0 && (s.cpr_multiplier - req.scenarios[0].cpr_multiplier).abs() < 1e-12 {
                // Same contractual cash flows, different discount curve. Reuse rather than regenerate.
                base_results
                    .iter()
                    .enumerate()
                    .map(|(i, base)| {
                        if let Some(base) = base {
                            let mut d = base.clone();
                            let floating = text(&req.trades[i], "rate_type_cd", "FIXED") == "FLOAT";
                            let discount_scenario =
                                if floating && req.settings.floating_discount == "base" {
                                    &req.scenarios[0]
                                } else {
                                    s
                                };
                            for f in &mut d.flows {
                                f.df = scenario_df(
                                    discount_scenario,
                                    fraction(req.as_of, f.date, "ACT/365"),
                                );
                                f.pv = f.total * f.df;
                            }
                            d.npv = d.flows.iter().map(|f| f.pv).sum();
                            Ok(d)
                        } else {
                            calculate(&req.trades[i], req, s)
                        }
                    })
                    .collect()
            } else if threads > 1 {
                let chunk = req.trades.len().div_ceil(threads).max(1);
                std::thread::scope(|scope| {
                    let handles: Vec<_> = req
                        .trades
                        .chunks(chunk)
                        .map(|c| {
                            scope.spawn(move || {
                                c.iter().map(|t| calculate(t, req, s)).collect::<Vec<_>>()
                            })
                        })
                        .collect();
                    handles
                        .into_iter()
                        .flat_map(|h| {
                            h.join()
                                .unwrap_or_else(|_| vec![Err("Ошибка потока расчёта".into())])
                        })
                        .collect()
                })
            } else {
                req.trades.iter().map(|t| calculate(t, req, s)).collect()
            };
        let mut npv = 0.0;
        let mut nii = 0.0;
        for (i, result) in results.into_iter().enumerate() {
            match result {
                Ok(mut d) => {
                    npv += d.npv;
                    nii += d.nii;
                    if si == 0 {
                        base_results[i] = Some(d.clone());
                        if !req.settings.detail && req.action != "flows" {
                            d.flows.clear();
                        }
                        details.push(d);
                    }
                }
                Err(message) => errors.push(
                    json!({"deal_id":req.trades[i]["deal_id"],"scenario":s.id,"message":message}),
                ),
            }
        }
        totals.push(json!({"id":s.id,"name":s.name,"npv":npv,"nii":nii}));
    }
    if !errors.is_empty() {
        return Ok(
            json!({"ok":false,"errors":errors,"engine":"Rust","version":env!("CARGO_PKG_VERSION")}),
        );
    }
    let base_npv = totals[0]["npv"].as_f64().unwrap();
    let base_nii = totals[0]["nii"].as_f64().unwrap();
    let mut worst = 0;
    let mut worst_delta = 0.0;
    for (i, t) in totals.iter_mut().enumerate() {
        let delta = t["npv"].as_f64().unwrap() - base_npv;
        t["dnpv"] = json!(delta);
        t["loss"] = json!(-delta);
        t["dnii"] = json!(t["nii"].as_f64().unwrap() - base_nii);
        if delta < worst_delta {
            worst_delta = delta;
            worst = i;
        }
    }
    let gross: f64 = req
        .trades
        .iter()
        .map(|t| number(t, "current_principal_amt", 0.0).abs())
        .sum();
    Ok(
        json!({"ok":true,"engine":"Rust","version":env!("CARGO_PKG_VERSION"),"date":req.as_of,"npv":base_npv,"nii":base_nii,"ec":-worst_delta,"worst_dnpv":worst_delta,"worst":totals[worst]["id"],"gross":gross,"count":req.trades.len(),"scenarios":totals,"deals":details}),
    )
}
fn main() {
    let stdin = io::stdin();
    let mut stdout = io::BufWriter::new(io::stdout());
    for line in stdin.lock().lines() {
        let answer = match line {
            Ok(line) => match serde_json::from_str::<Request>(&line) {
                Ok(req) => run(&req).unwrap_or_else(|e| json!({"ok":false,"error":e})),
                Err(e) => json!({"ok":false,"error":format!("Неверный JSON: {e}")}),
            },
            Err(e) => json!({"ok":false,"error":e.to_string()}),
        };
        if writeln!(stdout, "{answer}").is_err() {
            break;
        }
        let _ = stdout.flush();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn d(s: &str) -> Date {
        date(s).unwrap()
    }
    fn near(a: f64, b: f64) {
        assert!((a - b).abs() < 1e-7, "{a} != {b}");
    }
    #[test]
    fn day_counts() {
        near(
            fraction(d("2028-01-01"), d("2028-01-31"), "ACT/360"),
            30.0 / 360.0,
        );
        near(
            fraction(d("2028-01-01"), d("2028-01-31"), "ACT/ACT ISDA"),
            30.0 / 366.0,
        );
        near(
            fraction(d("2027-12-20"), d("2028-01-10"), "ACT/ACT"),
            12.0 / 365.0 + 9.0 / 366.0,
        );
    }
    #[test]
    fn calendar() {
        assert_eq!(add_months(d("2028-01-31"), 1, -1), d("2028-02-29"));
        assert_eq!(add_months(d("2026-01-30"), 2, 30), d("2026-03-30"));
    }
    #[test]
    fn irregular() {
        let r = schedule(d("2022-08-01"), "45D", 0, d("2023-01-01")).unwrap();
        assert_eq!(r[1], d("2022-09-15"));
        assert!(period("0M").is_err());
    }
    #[test]
    fn teacher_payment() {
        assert_eq!(
            (payment(5867055.19, 0.07 / 12.0, 244) * 100.0).floor() / 100.0,
            45145.55
        );
    }
    #[test]
    fn rejects_bad_floor() {
        assert!(
            bounded_rate(
                &json!({"cap_limit_interest_rate":0.01,"floor_limit_interest_rate":0.02}),
                "",
                0.015
            )
            .is_err()
        );
    }
    #[test]
    fn no_lookahead() {
        let r:Request=serde_json::from_value(json!({"as_of":"2022-08-31","trades":[],"scenarios":[],"fixings":[{"date":"2022-07-25","rate":0.08},{"date":"2022-09-19","rate":0.075}]})).unwrap();
        near(indicator(&r, d("2023-01-01"), r.as_of).unwrap(), 0.08);
    }
}
