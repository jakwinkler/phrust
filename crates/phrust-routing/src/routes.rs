//! Immutable selection rules for mixed process pools. The configured default
//! stays outside this table and never competes with an explicit rule.

use std::cmp::Reverse;
use std::collections::{HashMap, HashSet};

use regex_automata::meta::Regex;
use regex_syntax::hir::{Hir, Look};

use crate::route_path;

/// One path matcher. Literal paths and glob segments use decoded text.
#[derive(Clone, Debug, Eq, Hash, PartialEq)]
pub enum Selector {
    /// A literal prefix ending on a segment boundary.
    Prefix(String),
    /// The entire literal path, including any trailing slash.
    Exact(String),
    /// A whole path with single-segment stars and an optional final globstar.
    Glob(String),
    /// A Rust regular expression matched against the entire path.
    Regex(String),
}

/// The execution policy of one explicit pool.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Policy {
    /// A booted PHP application can serve multiple requests.
    Worker,
    /// External FastCGI responder. Process reuse is up to the backend.
    FastCgi,
    /// Rebuild the application per request in reusable children.
    RequestCycle,
    /// Each child may serve at most one HTTP request.
    SingleUse,
}

/// The path and method constraints of one pool, before compilation.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct RouteSpec {
    /// Policy priority wins over selector specificity.
    pub policy: Policy,
    /// A nonempty set of alternative selectors for this pool.
    pub selectors: Vec<Selector>,
    /// Allowed methods for a worker, or empty for all methods.
    pub methods: Vec<String>,
}

/// Compiled route selectors, in descending order of policy priority.
#[derive(Clone, Debug)]
pub struct RouteTable {
    policies: [Rules; 4],
    methods: Vec<Vec<String>>,
}

impl RouteTable {
    /// Compile and validate all explicit routes before the server starts.
    /// The caller checks that a method allowlist has a single-use default.
    pub fn compile(routes: Vec<RouteSpec>) -> Result<Self, String> {
        let mut seen = HashSet::new();
        for (index, route) in routes.iter().enumerate() {
            if route.selectors.is_empty() {
                return Err(format!(
                    "pool.route[{index}] requires at least one selector"
                ));
            }
            if !route.methods.is_empty() && route.policy != Policy::Worker {
                return Err(format!("pool.route[{index}].methods requires worker mode"));
            }
            let mut methods = HashSet::new();
            for method in &route.methods {
                if !valid_method(method) || !methods.insert(method) {
                    return Err(format!(
                        "pool.route[{index}] invalid or duplicate method {method:?}"
                    ));
                }
            }
            for selector in &route.selectors {
                if let Selector::Prefix(path) | Selector::Exact(path) | Selector::Glob(path) =
                    selector
                    && (path.contains('%') || route_path(path).is_none())
                {
                    return Err(format!(
                        "pool.route[{index}] expected an absolute decoded path in {selector:?}"
                    ));
                }
                if !seen.insert(selector) {
                    return Err(format!(
                        "pool.route[{index}] duplicate selector {selector:?}"
                    ));
                }
            }
        }
        Ok(Self {
            policies: [
                Rules::compile(&routes, Policy::SingleUse)?,
                Rules::compile(&routes, Policy::RequestCycle)?,
                Rules::compile(&routes, Policy::FastCgi)?,
                Rules::compile(&routes, Policy::Worker)?,
            ],
            methods: routes.into_iter().map(|route| route.methods).collect(),
        })
    }

    /// Return the original route index for a path validated by [route_path].
    /// A method mismatch on the winning route selects the default (`None`).
    pub fn select(&self, path: &str, method: &str) -> Option<usize> {
        let index = self.policies.iter().find_map(|rules| rules.select(path))?;
        let methods = &self.methods[index];
        (methods.is_empty() || methods.iter().any(|allowed| allowed == method)).then_some(index)
    }
}

// HTTP method names are case-sensitive tokens.
fn valid_method(method: &str) -> bool {
    !method.is_empty()
        && method
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"!#$%&'*+-.^_`|~".contains(&c))
}

#[derive(Clone, Debug, Default)]
struct Rules {
    exact: HashMap<String, usize>,
    prefixes: Vec<(String, usize)>,
    globs: Vec<(Glob, usize)>,
    regex: Option<Regex>,
    regex_routes: Vec<usize>,
}

// Bound parsing per expression and the compiled automaton per policy.
// One regex search covers all of a policy's expressions in declaration order.
const MAX_REGEX_BYTES: usize = 4096;
const MAX_REGEXES: usize = 64;
const AUTOMATON_BYTES: usize = 1 << 20;

impl Rules {
    fn compile(routes: &[RouteSpec], policy: Policy) -> Result<Self, String> {
        let mut rules = Self::default();
        let mut patterns = Vec::new();
        for (index, route) in routes
            .iter()
            .enumerate()
            .filter(|(_, r)| r.policy == policy)
        {
            for selector in &route.selectors {
                match selector {
                    Selector::Exact(path) => {
                        rules.exact.insert(path.clone(), index);
                    }
                    Selector::Prefix(path) => rules.prefixes.push((path.clone(), index)),
                    Selector::Glob(path) => {
                        let glob = Glob::compile(path).map_err(|error| {
                            format!("pool.route[{index}] invalid glob {path:?}: {error}")
                        })?;
                        rules.globs.push((glob, index));
                    }
                    Selector::Regex(pattern) => {
                        if patterns.len() >= MAX_REGEXES {
                            return Err(format!(
                                "pool.route[{index}] exceeds the {MAX_REGEXES} regexes per policy limit"
                            ));
                        }
                        patterns.push(anchored(pattern).map_err(|error| {
                            format!("pool.route[{index}] invalid regex: {error}")
                        })?);
                        rules.regex_routes.push(index);
                    }
                }
            }
        }

        rules
            .prefixes
            .sort_by_key(|(prefix, _)| Reverse(prefix.len()));
        if !patterns.is_empty() {
            let config = Regex::config()
                .nfa_size_limit(Some(AUTOMATON_BYTES))
                .hybrid_cache_capacity(AUTOMATON_BYTES);
            rules.regex = Some(
                Regex::builder()
                    .configure(config)
                    .build_many_from_hir(&patterns)
                    .map_err(|error| {
                        format!("cannot compile {policy:?} route regexes (1 MiB budget): {error}")
                    })?,
            );
        }
        Ok(rules)
    }

    fn select(&self, path: &str) -> Option<usize> {
        if let Some(&index) = self.exact.get(path) {
            return Some(index);
        }
        for (prefix, index) in &self.prefixes {
            if let Some(rest) = path.strip_prefix(prefix)
                && (rest.is_empty() || prefix.ends_with('/') || rest.starts_with('/'))
            {
                return Some(*index);
            }
        }
        for (glob, index) in &self.globs {
            if glob.matches(path) {
                return Some(*index);
            }
        }
        let hit = self.regex.as_ref()?.find(path)?;
        Some(self.regex_routes[hit.pattern().as_usize()])
    }
}

// Anchor the parsed expression. Alternation and inline flags cannot change
// the scope of either assertion.
fn anchored(pattern: &str) -> Result<Hir, String> {
    if pattern.is_empty() || pattern.len() > MAX_REGEX_BYTES {
        return Err(format!("expected 1–{MAX_REGEX_BYTES} bytes"));
    }
    let hir = regex_syntax::parse(pattern).map_err(|error| error.to_string())?;
    Ok(Hir::concat(vec![
        Hir::look(Look::Start),
        hir,
        Hir::look(Look::End),
    ]))
}

/// Two captures split a decoded path into the configured script and PATH_INFO.
/// The script capture can verify a controller but can never choose one.
#[derive(Clone, Debug)]
pub struct SplitPathInfo(Regex);

impl SplitPathInfo {
    /// Compile once with the same full-path and size constraints as a route.
    pub fn compile(pattern: &str) -> Result<Self, String> {
        let regex = Regex::builder()
            .configure(
                Regex::config()
                    .nfa_size_limit(Some(AUTOMATON_BYTES))
                    .hybrid_cache_capacity(AUTOMATON_BYTES),
            )
            .build_from_hir(&anchored(pattern)?)
            .map_err(|error| error.to_string())?;
        if regex.captures_len() != 3 {
            return Err("expected two capture groups for the script and PATH_INFO".into());
        }
        Ok(Self(regex))
    }

    /// Return the suffix for a fixed controller, or refuse a mismatched path.
    pub fn split<'a>(&self, path: &'a str, script: &str) -> Option<&'a str> {
        if path == script {
            return Some("");
        }
        let suffix = path.strip_prefix(script)?;
        if !suffix.starts_with('/') {
            return None;
        }
        let mut captures = self.0.create_captures();
        self.0.captures(path, &mut captures);
        let first = captures.get_group(1)?;
        let second = captures.get_group(2)?;
        (first.start == 0
            && first.end == script.len()
            && second.start == first.end
            && second.end == path.len())
        .then_some(suffix)
    }
}

#[derive(Clone, Debug)]
struct Glob {
    segments: Vec<String>,
    descendants: bool,
}

impl Glob {
    fn compile(path: &str) -> Result<Self, &'static str> {
        let descendants = path.ends_with("/**");
        let body = path.strip_suffix("/**").unwrap_or(path);
        let mut segments = Vec::new();
        for segment in body.split('/').skip(1) {
            if segment != "*" && segment.contains('*') {
                return Err("use * as a whole segment and ** only at the end");
            }
            segments.push(segment.to_owned());
        }
        Ok(Self {
            segments,
            descendants,
        })
    }

    fn matches(&self, path: &str) -> bool {
        let mut parts = path.split('/').skip(1);
        for segment in &self.segments {
            let Some(part) = parts.next() else {
                return false;
            };
            if segment == "*" {
                if part.is_empty() {
                    return false;
                }
            } else if part != segment {
                return false;
            }
        }
        self.descendants || parts.next().is_none()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use Policy::{FastCgi, RequestCycle, SingleUse, Worker};
    use Selector::{Exact, Glob, Prefix, Regex};

    fn route(policy: Policy, selector: Selector) -> RouteSpec {
        RouteSpec {
            policy,
            selectors: vec![selector],
            methods: vec![],
        }
    }

    #[test]
    fn one_checkout_pool_for_the_storefront_rest_and_provider() {
        let catalog = RouteSpec {
            methods: vec!["GET".into(), "HEAD".into()],
            ..route(Worker, Prefix("/catalog".into()))
        };
        let checkout = RouteSpec {
            policy: SingleUse,
            methods: vec![],
            selectors: vec![
                Prefix("/checkout".into()),
                Glob("/*/checkout/**".into()),
                Exact("/payments/provider/callback".into()),
                Regex(
                    "/rest/(?:[^/]+/)?V1/(?:carts/mine|guest-carts/[^/]+)/payment-information/?"
                        .into(),
                ),
            ],
        };
        let table = RouteTable::compile(vec![catalog, checkout]).unwrap();
        for (method, path, expected) in [
            ("GET", "/catalog", Some(0)),
            ("HEAD", "/catalog/shoes", Some(0)),
            ("POST", "/catalog/shoes", None),
            ("GET", "/Catalog", None),
            ("GET", "/checkout", Some(1)),
            ("POST", "/checkout/address", Some(1)),
            ("GET", "/checkout-old", None),
            ("GET", "/catalog/checkout/review", Some(1)),
            ("GET", "/de/checkout", Some(1)),
            ("GET", "/de/checkout/", Some(1)),
            ("GET", "/en/checkout/cart/item/", Some(1)),
            ("GET", "/one/two/checkout", None),
            ("POST", "/payments/provider/callback", Some(1)),
            ("POST", "/payments/provider/callback/", None),
            ("POST", "/payments/provider/callback/history", None),
            (
                "POST",
                "/rest/default/V1/carts/mine/payment-information",
                Some(1),
            ),
            (
                "POST",
                "/rest/V1/guest-carts/id/payment-information/",
                Some(1),
            ),
            (
                "POST",
                "/rest/V1/carts/mine/payment-information-extra",
                None,
            ),
            ("POST", "/graphql", None),
        ] {
            assert_eq!(table.select(path, method), expected, "{method} {path}");
        }
    }

    #[test]
    fn split_requires_both_captures_to_cover_the_fixed_controller_and_suffix() {
        let script = "/update/index.php";
        let split = SplitPathInfo::compile(r"^(/update/index\.php)(/.+)$").unwrap();
        assert_eq!(split.split(script, script), Some(""));
        assert_eq!(
            split.split("/update/index.php/test/商品", script),
            Some("/test/商品")
        );
        for path in ["/update", "/update/index.php/", "/update/other.php/x"] {
            assert_eq!(split.split(path, script), None);
        }
        for pattern in [r"^(.+)$", r"(.+)(.)(.+)", "("] {
            assert!(SplitPathInfo::compile(pattern).is_err());
        }
        for pattern in [r"(.+)/(.+)", r"(.+)(/.*)/x", r"(.+)(/.*)"] {
            let other = SplitPathInfo::compile(pattern).unwrap();
            assert_eq!(other.split("/update/index.php/a/x", script), None);
        }
    }

    #[test]
    fn isolation_wins_before_specificity_in_any_order() {
        let mut routes = vec![
            route(Worker, Exact("/catalog/checkout/pay".into())),
            route(Worker, Prefix("/catalog".into())),
            route(Worker, Exact("/catalog/admin".into())),
            route(FastCgi, Glob("/catalog/admin/**".into())),
            route(FastCgi, Prefix("/catalog/checkout/confirm".into())),
            route(FastCgi, Exact("/catalog/checkout/review/cart".into())),
            route(RequestCycle, Prefix("/catalog/checkout".into())),
            route(SingleUse, Regex("/catalog/checkout/pay".into())),
            route(SingleUse, Glob("/*/checkout/review/**".into())),
        ];
        for _ in 0..2 {
            let table = RouteTable::compile(routes.clone()).unwrap();
            for (path, policy) in [
                ("/catalog/checkout/pay", SingleUse),
                ("/catalog/checkout/review/cart", SingleUse),
                ("/catalog/checkout", RequestCycle),
                ("/catalog/checkout/confirm", RequestCycle),
                ("/catalog/admin", FastCgi),
                ("/catalog/shoes", Worker),
            ] {
                let index = table.select(path, "GET").unwrap();
                assert_eq!(routes[index].policy, policy, "{path}");
            }
            routes.reverse();
        }
    }

    #[test]
    fn equal_policy_uses_specificity_then_declaration_order() {
        let table = RouteTable::compile(vec![
            route(Worker, Regex("/(shop|pay)/.*".into())),
            route(Worker, Regex("/pay/.*".into())),
            route(Worker, Glob("/shop/**".into())),
            route(Worker, Glob("/shop/*".into())),
            route(Worker, Prefix("/shop/item".into())),
            route(Worker, Prefix("/shop/item/".into())),
            route(Worker, Prefix("/shop/item/sale".into())),
            route(Worker, Exact("/shop/item/sale".into())),
        ])
        .unwrap();
        for (path, expected) in [
            ("/pay/card", 0),
            ("/shop/other", 2),
            ("/shop/item", 4),
            ("/shop/item/", 5),
            ("/shop/item/new", 5),
            ("/shop/item/sale/", 6),
            ("/shop/item/sale", 7),
        ] {
            assert_eq!(table.select(path, "GET"), Some(expected), "{path}");
        }
    }

    #[test]
    fn method_mismatch_never_reconsiders_a_weaker_match() {
        let table = RouteTable::compile(vec![
            route(Worker, Prefix("/".into())),
            RouteSpec {
                methods: vec!["GET".into()],
                ..route(Worker, Prefix("/shop".into()))
            },
        ])
        .unwrap();
        assert_eq!(table.select("/shop", "GET"), Some(1));
        assert_eq!(table.select("/shop", "get"), None);
        assert_eq!(table.select("/shop", "HEAD"), None);
        assert_eq!(table.select("/shop", "POST"), None);
        assert_eq!(table.select("/other", "POST"), Some(0));
        assert_eq!(
            RouteTable::compile(vec![]).unwrap().select("/", "GET"),
            None
        );
    }

    #[test]
    fn stars_in_a_prefix_are_literal_and_glob_stars_consume_whole_segments() {
        let table = RouteTable::compile(vec![
            route(Worker, Prefix("/shop/*".into())),
            route(Worker, Glob("/shop/*".into())),
            route(Worker, Glob("/shop/*/".into())),
            route(Worker, Glob("/**".into())),
        ])
        .unwrap();
        for (path, expected) in [
            ("/shop/*", 0),
            ("/shop/*/more", 0),
            ("/shop/item", 1),
            ("/shop/item/", 2),
            ("/shop", 3),
            ("/shop/", 3),
            ("/shop/item/more", 3),
            ("/", 3),
        ] {
            assert_eq!(table.select(path, "GET"), Some(expected), "{path}");
        }
    }

    #[test]
    fn regexes_are_anchored_even_with_alternatives_and_inline_flags() {
        let table = RouteTable::compile(vec![
            route(Worker, Regex("/shop|/shop/cart|/pay".into())),
            route(Worker, Regex("(?x)/hello # trailing comment".into())),
        ])
        .unwrap();
        assert_eq!(table.select("/shop/cart", "GET"), Some(0));
        assert_eq!(table.select("/pay", "GET"), Some(0));
        assert_eq!(table.select("/hello", "GET"), Some(1));
        for path in ["/shop/", "/shop/cart/item", "/other/pay", "/hello-world"] {
            assert_eq!(table.select(path, "GET"), None, "{path}");
        }
    }

    #[test]
    fn reject_empty_duplicate_or_invalid_selectors_and_methods() {
        let base = route(Worker, Prefix("/catalog".into()));
        let mut empty = base.clone();
        empty.selectors.clear();
        assert!(RouteTable::compile(vec![empty]).is_err());
        let mut duplicate = base.clone();
        duplicate.selectors.extend(base.selectors.clone());
        assert!(RouteTable::compile(vec![duplicate]).is_err());
        for selector in [
            Prefix("/catalog".into()),
            Exact("/shop".into()),
            Glob("/*/shop".into()),
            Regex("/shop/.*".into()),
        ] {
            let same = vec![route(Worker, selector.clone()), route(SingleUse, selector)];
            assert!(RouteTable::compile(same).is_err());
        }
        for selector in [
            Prefix("relative".into()),
            Prefix("/bad%20path".into()),
            Exact("/shop?param=x".into()),
            Glob("".into()),
            Glob("/shop/**/".into()),
            Glob("/shop/**/item".into()),
            Glob("/shop/***".into()),
            Glob("/shop/ab*".into()),
            Glob("/shop//item".into()),
            Regex("".into()),
            Regex("/unclosed(".into()),
            Regex(r"/(foo)/\1".into()),
            Regex("/(?=foo)".into()),
        ] {
            assert!(
                RouteTable::compile(vec![route(SingleUse, selector.clone())]).is_err(),
                "{selector:?}"
            );
        }
        for methods in [
            vec!["".into()],
            vec!["GET".into(), "GET".into()],
            vec!["GET POST".into()],
        ] {
            let spec = RouteSpec {
                methods,
                ..base.clone()
            };
            assert!(RouteTable::compile(vec![spec]).is_err());
        }
        let spec = RouteSpec {
            policy: SingleUse,
            methods: vec!["GET".into()],
            ..base
        };
        assert!(RouteTable::compile(vec![spec]).is_err());
    }

    #[test]
    fn limit_regex_input_and_compilation_cost() {
        for pattern in ["/a{1000000}".to_owned(), "x".repeat(MAX_REGEX_BYTES + 1)] {
            let spec = route(Worker, Regex(pattern));
            assert!(RouteTable::compile(vec![spec]).is_err());
        }
        let specs = (0..=MAX_REGEXES)
            .map(|index| route(Worker, Regex(format!("/{index}"))))
            .collect();
        assert!(RouteTable::compile(specs).is_err());
    }
}
