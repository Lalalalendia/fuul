from importlib import import_module

from full_cycle_app.sources.parsers.site_profiles import (
    SiteParserProfile,
    builtin_profile_module_name,
    builtin_site_domains,
    load_builtin_site_profiles,
)


def test_every_builtin_domain_has_its_own_python_profile_module() -> None:
    domains = builtin_site_domains()
    profiles = load_builtin_site_profiles()

    assert len(profiles) == len(domains)
    assert {"ffxs8.com", "greatlyname.com", "quanben-xiaoshuo.com", "101kanshu.com"} <= domains

    module_names: set[str] = set()
    profile_domains: set[str] = set()
    for profile in profiles:
        assert isinstance(profile, SiteParserProfile)
        assert len(profile.domains) == 1
        domain = profile.domains[0]
        module_name = builtin_profile_module_name(domain)
        assert module_name
        assert module_name not in module_names
        module = import_module(f"full_cycle_app.sources.parsers.builtin_sites.{module_name}")
        rebuilt = module.build_profile(SiteParserProfile).normalized()
        assert rebuilt.domains == [domain]
        module_names.add(module_name)
        profile_domains.add(domain)

    assert profile_domains == domains
