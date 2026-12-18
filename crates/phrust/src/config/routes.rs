//! Compile a mixed plan before starting any listeners or PHP processes.
use std::collections::{BTreeMap, HashSet};
use std::path::{Path, PathBuf};

use phrust_routing::{Policy, Resolution, RouteSpec, RouteTable, Selector};
use phrust_zygote::Isolation;
use serde::Deserialize;

use super::{Config, RequestFormat, default_children};

/// Public pool policy. Single-use lowers to an ordinary request cycle, with
/// retirement enforced independently by the PHP child and the master.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Deserialize, clap::ValueEnum)]
#[serde(rename_all = "kebab-case")]
pub enum Mode {
    Worker,
    #[default]
    RequestCycle,
    SingleUse,
    ForkPerRequest,
}

impl Mode {
    pub fn isolation(self) -> Isolation {
        match self {
            Self::Worker => Isolation::Worker,
            Self::RequestCycle | Self::SingleUse => Isolation::RequestCycle,
            Self::ForkPerRequest => Isolation::ForkPerRequest,
        }
    }

    pub fn policy(self) -> Option<Policy> {
        match self {
            Self::Worker => Some(Policy::Worker),
            Self::RequestCycle => Some(Policy::RequestCycle),
            Self::SingleUse => Some(Policy::SingleUse),
            Self::ForkPerRequest => None,
        }
    }

    pub fn default_requests_per_child(self) -> u32 {
        if self == Self::SingleUse {
            1
        } else {
            self.isolation().default_requests_per_child()
        }
    }

    fn validate(
        self,
        limit: Option<u32>,
        worker: Option<&Path>,
        format: Option<RequestFormat>,
    ) -> Result<(), String> {
        if self.policy().is_none() {
            return Err("mixed routing cannot use fork-per-request".into());
        }
        if self == Self::SingleUse && limit.is_some_and(|n| n != 1) {
            return Err("single-use requires requests_per_child = 1 or an omitted limit".into());
        }
        if self == Self::Worker {
            readable_file(worker.ok_or("worker mode requires a worker script")?)?;
        } else if worker.is_some() || format == Some(RequestFormat::Native) {
            return Err("only worker mode accepts a worker script or native input".into());
        }
        Ok(())
    }
}

#[derive(Debug, Clone, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Matcher {
    Exact(String),
    Prefix(String),
    Glob(String),
    Regex(String),
}

impl From<Matcher> for Selector {
    fn from(value: Matcher) -> Self {
        match value {
            Matcher::Exact(s) => Self::Exact(s),
            Matcher::Prefix(s) => Self::Prefix(s),
            Matcher::Glob(s) => Self::Glob(s),
            Matcher::Regex(s) => Self::Regex(s),
        }
    }
}

/// One process pool, regardless of how many paths it handles.
#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Route {
    pub prefix: Option<String>,
    name: Option<String>,
    matches: Option<Vec<Matcher>>,
    methods: Option<Vec<String>>,
    pub mode: Option<Mode>,
    pub index: Option<String>,
    pub worker: Option<PathBuf>,
    pub request_format: Option<RequestFormat>,
    pub requests_per_child: Option<u32>,
    #[serde(default = "default_children")]
    pub children: usize,
    #[serde(default)]
    pub env: BTreeMap<String, String>,
}

impl Route {
    pub(super) fn is_explicit(&self) -> bool {
        self.mode.is_some()
            || self.index.is_some()
            || self.name.is_some()
            || self.methods.is_some()
            || self.matches.is_some()
            || self.requests_per_child.is_some()
    }

    pub fn label(&self) -> &str {
        self.name
            .as_deref()
            .or(self.prefix.as_deref())
            .expect("validated pool name or prefix")
    }

    fn spec(&self, default: Mode) -> Result<RouteSpec, String> {
        let mode = self
            .mode
            .ok_or("every route in a mixed plan must declare mode")?;
        mode.validate(
            self.requests_per_child,
            self.worker.as_deref(),
            self.request_format,
        )?;
        if let Some(methods) = &self.methods
            && (methods.is_empty() || default != Mode::SingleUse || mode != Mode::Worker)
        {
            return Err(
                "methods requires a nonempty worker allowlist and a single-use default".into(),
            );
        }
        if let Some(name) = &self.name
            && (matches!(name.as_str(), "" | "default" | "fallback")
                || !name
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'-' | b'.')))
        {
            return Err(format!("invalid or reserved pool name {name:?}"));
        }
        let selectors = match (&self.prefix, &self.matches) {
            (Some(prefix), None) => vec![Selector::Prefix(prefix.clone())],
            (None, Some(entries)) if self.name.is_some() => {
                entries.iter().cloned().map(Selector::from).collect()
            }
            _ => return Err("set either prefix or a name and matches array".into()),
        };
        if self
            .env
            .iter()
            .any(|(key, value)| key.is_empty() || key.contains(['=', '\0']) || value.contains('\0'))
        {
            return Err("invalid route environment variable".into());
        }
        let policy = mode.policy().expect("validated mixed policy");
        Ok(RouteSpec {
            policy,
            selectors,
            methods: self.methods.clone().unwrap_or_default(),
        })
    }
}

fn readable_file(path: &Path) -> Result<(), String> {
    if !path.is_file() {
        return Err(format!("expected a regular file at {}", path.display()));
    }
    std::fs::File::open(path)
        .map(|_| ())
        .map_err(|e| format!("cannot read {}: {e}", path.display()))
}

impl Config {
    pub(super) fn compile_mixed(&self) -> Result<RouteTable, String> {
        let pool = &self.pool;
        if pool.direct || pool.in_process || pool.amphp || pool.preboot || self.php.boot.is_some() {
            return Err("single-use and mixed routing require master dispatch without preboot, php.boot, in-process or AMPHP".into());
        }
        pool.mode.validate(
            pool.requests_per_child,
            self.php.worker.as_deref(),
            Some(pool.request_format),
        )?;
        let root = self
            .php
            .docroot
            .as_deref()
            .ok_or("single-use and mixed routing require php.docroot")?;
        let routing = phrust_routing::Routing {
            no_execute: self.routing.no_execute.clone(),
            ..Default::default()
        };
        // Apply the same file, containment and no-execute checks as discovery,
        // even on sites that normally resolve everything to a controller.
        let controller = |name: &str| {
            let path = format!("/{name}");
            if name.ends_with(".php")
                && !name.contains('%')
                && phrust_routing::route_path(&path).is_some()
                && root.join(name).is_file()
                && let Resolution::Script {
                    path: resolved,
                    path_info,
                    ..
                } = phrust_routing::resolve(root, &path, &self.php.index, &routing)
                && path_info.is_empty()
            {
                return readable_file(&resolved);
            }
            Err(format!(
                "invalid, missing or disallowed PHP controller {name:?}"
            ))
        };
        controller(&self.php.index)?;
        if !self.routing.fallbacks.is_empty() && pool.fallback_children == 0 {
            return Err("mixed routing requires fallback_children for routing.fallback".into());
        }
        for fallback in &self.routing.fallbacks {
            controller(&fallback.script)?;
        }
        let mut capacity = pool.children.checked_add(pool.fallback_children);
        let mut specs = Vec::with_capacity(pool.route.len());
        let mut labels = HashSet::new();
        for (i, route) in pool.route.iter().enumerate() {
            specs.push(
                route
                    .spec(pool.mode)
                    .map_err(|e| format!("pool.route[{i}]: {e}"))?,
            );
            if !labels.insert(route.label()) {
                return Err(format!("duplicate pool.route label {:?}", route.label()));
            }
            if let Some(index) = &route.index {
                controller(index)?;
            }
            capacity = capacity.and_then(|total| total.checked_add(route.children));
        }
        if !capacity.is_some_and(phrust_master::Pool::supports_concurrency) {
            return Err("invalid total process pool capacity".into());
        }
        RouteTable::compile(specs)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture(text: &str) -> String {
        text.replace(
            "fixtures/mixed",
            concat!(env!("CARGO_MANIFEST_DIR"), "/../../fixtures/mixed"),
        )
    }

    fn parse(settings: &str) -> Result<Config, String> {
        Config::parse(&fixture(&format!(
            "[php]\ndocroot='fixtures/mixed/pub'\n{settings}"
        )))
    }

    #[test]
    fn sample_compiles_to_one_target_per_pool() {
        let config = Config::decode(&fixture(include_str!(
            "../../../../fixtures/mixed/phrust.toml"
        )))
        .unwrap();
        let routes = config.validate().unwrap().unwrap();
        assert_eq!(config.pool.mode.isolation(), Isolation::RequestCycle);
        assert_eq!(config.pool.requests_per_child(), 1);
        assert_eq!(routes.select("/catalog/item", "GET"), Some(0));
        assert_eq!(routes.select("/catalog/item", "POST"), None);
        assert_eq!(routes.select("/catalog/checkout", "GET"), Some(1));
        assert_eq!(
            routes.select("/rest/en/V1/carts/mine/payment-information", "POST"),
            Some(1)
        );
        assert_eq!(routes.select("/graphql", "POST"), None);
    }

    #[test]
    fn single_use_refuses_conflicting_process_settings() {
        for key in [
            "requests_per_child=0",
            "requests_per_child=2",
            "direct=true",
            "in_process=true",
            "preboot=true",
            "amphp=true",
            "request_format='native'",
            "recycle_memory_mib=1",
            "children=9223372036854775807",
        ] {
            assert!(
                parse(&format!("[pool]\nmode='single-use'\n{key}")).is_err(),
                "{key}"
            );
        }
        for key in [
            "worker='fixtures/mixed/worker.php'",
            "boot='fixtures/mixed/worker.php'",
            "index='../worker.php'",
            "index='missing.php'",
            "index='/index.php'",
            "[routing]\nno_execute=['/']",
            "[[routing.fallback]]\nprefix='/static/'\nscript='static.php'",
        ] {
            assert!(
                parse(&format!("{key}\n[pool]\nmode='single-use'")).is_err(),
                "{key}"
            );
        }
        assert!(parse("[pool]\nmode='single-use'\nrequests_per_child=1").is_ok());
        assert!(Config::parse("[php]\nhandler='index.php'\n[pool]\nmode='single-use'").is_err());
    }

    #[test]
    fn mixed_routes_validate_the_whole_plan() {
        let single = "[pool]\nmode='single-use'\n[[pool.route]]\n";
        for route in [
            "prefix='/x'\nworker='fixtures/mixed/worker.php'",
            "prefix='/x'\nmode='fork-per-request'",
            "prefix='/x'\nmode='worker'",
            "prefix='/x'\nmode='worker'\nworker='missing.php'",
            "prefix='/x'\nmode='worker'\nworker='fixtures/mixed/worker.php'\nmethods=[]",
            "prefix='/x'\nmode='request-cycle'\nrequest_format='native'",
            "prefix='/x'\nmode='request-cycle'\nmethods=['GET']",
            "prefix='/x'\nmode='single-use'\nrequests_per_child=0",
            "prefix='/x'\nmode='single-use'\nenv={ 'x=y'='x' }",
            "prefix='/x'\nmode='single-use'\nworker='fixtures/mixed/worker.php'",
            "prefix='/x'\nmode='single-use'\nindex='../worker.php'",
            "prefix='/x'\nmode='single-use'\nindex='missing.php'",
            "prefix='/x'\nmode='single-use'\nname='fallback'",
            "prefix='/x'\nmode='single-use'\nname='default'",
            "prefix='/x'\nmode='single-use'\nname='x'\nmatches=[{prefix='/y'}]",
            "mode='single-use'\nmatches=[{exact='/pay'}]",
            "mode='single-use'\nname='x'\nmatches=[]",
            "mode='single-use'\nname='x'\nmatches=[{exact='/x',glob='/*'}]",
            "mode='single-use'\nname='x'\nmatches=[{unknown='/x'}]",
            "mode='single-use'\nname='x'\nmatches=[{regex='('}]",
            "mode='single-use'\nname='x'\nprefix='/x'\n[[pool.route]]\nmode='worker'\nname='x'\nprefix='/y'\nworker='fixtures/mixed/worker.php'",
        ] {
            assert!(parse(&format!("{single}{route}")).is_err(), "{route}");
        }
        let worker = "[[pool.route]]\nprefix='/x'\nmode='worker'\nworker='fixtures/mixed/worker.php'\nrequest_format='native'";
        assert!(parse(worker).is_ok());
        assert!(parse(&format!("{worker}\nmethods=['POST']")).is_err());
        assert!(
            parse(&format!(
                "[pool]\nmode='single-use'\n{worker}\nmethods=['POST']"
            ))
            .is_ok()
        );
    }
}
