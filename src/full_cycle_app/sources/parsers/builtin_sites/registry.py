from __future__ import annotations


from . import site_101kks_com
from . import site_101kanshu_com
from . import site_twbook_cc
from . import site_ixdzs8_com
from . import site_twkan_com
from . import site_banxiatw_com
from . import site_5scw_com
from . import site_27k_net
from . import site_biquge_tw
from . import site_69shuba_com
from . import site_ixdzs_tw
from . import site_drxsw_com
from . import site_quanben5_com
from . import site_quanben_xiaoshuo_com
from . import site_greatlyname_com
from . import site_ffxs8_com
from . import site_pinellianovel_com
from . import site_wtr_lab_com
from . import site_shuhaixsw_com
from . import site_westnovel_com
from . import site_uuks5_com
from . import site_novelbin_com
from . import site_shengxuxu_net
from . import site_sudugu_org
from . import site_xqishuta_net
from . import site_m_xqishuta_net
from . import site_qishupu_com
from . import site_ttks_tw
from . import site_kelexs_com
from . import site_novlove_com
from . import site_lightnovelworld_org
from . import site_vvnovel_com
from . import site_sxgread_com
from . import site_xxbiqu_com
from . import site_m_po18cg_com
from . import site_shubaowb_com
from . import site_seyuwen_com
from . import site_m_u9mm_com
from . import site_wodeshucheng_net
from . import site_banxianovel_com
from . import site_84kanshu_com
from . import site_qidiy_com
from . import site_timotxt_com
from . import site_nana00_com
from . import site_fictionzone_net


_PROFILE_MODULES: tuple[tuple[str, object], ...] = (
    ('101kks.com', site_101kks_com),
    ('101kanshu.com', site_101kanshu_com),
    ('twbook.cc', site_twbook_cc),
    ('ixdzs8.com', site_ixdzs8_com),
    ('twkan.com', site_twkan_com),
    ('banxiatw.com', site_banxiatw_com),
    ('5scw.com', site_5scw_com),
    ('27k.net', site_27k_net),
    ('biquge.tw', site_biquge_tw),
    ('69shuba.com', site_69shuba_com),
    ('ixdzs.tw', site_ixdzs_tw),
    ('drxsw.com', site_drxsw_com),
    ('quanben5.com', site_quanben5_com),
    ('quanben-xiaoshuo.com', site_quanben_xiaoshuo_com),
    ('greatlyname.com', site_greatlyname_com),
    ('ffxs8.com', site_ffxs8_com),
    ('pinellianovel.com', site_pinellianovel_com),
    ('wtr-lab.com', site_wtr_lab_com),
    ('shuhaixsw.com', site_shuhaixsw_com),
    ('westnovel.com', site_westnovel_com),
    ('uuks5.com', site_uuks5_com),
    ('novelbin.com', site_novelbin_com),
    ('shengxuxu.net', site_shengxuxu_net),
    ('sudugu.org', site_sudugu_org),
    ('xqishuta.net', site_xqishuta_net),
    ('m.xqishuta.net', site_m_xqishuta_net),
    ('qishupu.com', site_qishupu_com),
    ('ttks.tw', site_ttks_tw),
    ('kelexs.com', site_kelexs_com),
    ('novlove.com', site_novlove_com),
    ('lightnovelworld.org', site_lightnovelworld_org),
    ('vvnovel.com', site_vvnovel_com),
    ('sxgread.com', site_sxgread_com),
    ('xxbiqu.com', site_xxbiqu_com),
    ('m.po18cg.com', site_m_po18cg_com),
    ('shubaowb.com', site_shubaowb_com),
    ('seyuwen.com', site_seyuwen_com),
    ('m.u9mm.com', site_m_u9mm_com),
    ('wodeshucheng.net', site_wodeshucheng_net),
    ('banxianovel.com', site_banxianovel_com),
    ('84kanshu.com', site_84kanshu_com),
    ('qidiy.com', site_qidiy_com),
    ('timotxt.com', site_timotxt_com),
    ('nana00.com', site_nana00_com),
    ('fictionzone.net', site_fictionzone_net),
)

_LEGACY_UNSUPPORTED_DOMAINS = frozenset({"erciyan.com"})


def builtin_domains() -> frozenset[str]:
    return frozenset(domain for domain, _module in _PROFILE_MODULES)


def legacy_unsupported_domains() -> frozenset[str]:
    """Domains kept for old DB compatibility but intentionally unsupported now."""
    return _LEGACY_UNSUPPORTED_DOMAINS


def load_builtin_profiles(profile_cls) -> list:
    return [module.build_profile(profile_cls).normalized() for _domain, module in _PROFILE_MODULES]


def get_builtin_profile(domain: str, profile_cls):
    clean = str(domain or "").strip().lower().split(":", 1)[0].removeprefix("www.")
    for known_domain, module in _PROFILE_MODULES:
        if clean == known_domain:
            return module.build_profile(profile_cls).normalized()
    return None


def get_builtin_module(domain: str):
    clean = str(domain or "").strip().lower().split(":", 1)[0].removeprefix("www.")
    for known_domain, module in _PROFILE_MODULES:
        if clean == known_domain:
            return module
    return None


def module_name_for_domain(domain: str) -> str:
    clean = str(domain or "").strip().lower().split(":", 1)[0].removeprefix("www.")
    for known_domain, module in _PROFILE_MODULES:
        if clean == known_domain:
            return module.__name__.rsplit(".", 1)[-1]
    return ""
