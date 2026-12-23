from tft_assistant.data import DataStore
from tft_assistant.lookup import augment_search, compare_augments
from tft_assistant.comp_library import CompLibrary
from tft_assistant.tw_text import ui_text


def test_tw_game_terms(monkeypatch):
    monkeypatch.setenv('TDE_TW', '1')
    catalog = DataStore().load()
    for kind, group in catalog.entities.items():
        for key, entry in group.items():
            name = catalog.display_name(key)
            assert ui_text(name) == name
            if key != 'DA_HeartOfSteel':
                assert ui_text(entry['name']) == name
    assert ui_text('心之钢 · 阿狸 / 瑟提') == '心鋼之聲 · 阿璃 / 賽特'
    assert ui_text('造成真实伤害') == '造成真實傷害'
    assert ui_text('<b>海克斯</b>') == '<b>增幅裝置</b>'
    assert ui_text('https://example.org/阿狸') == 'https://example.org/阿狸'
    monkeypatch.delenv('TDE_TW')
    assert ui_text('心之钢 · 阿狸') == '心之钢 · 阿狸'


def test_tw_augment_names(monkeypatch):
    monkeypatch.setenv('TDE_TW', '1')
    catalog = DataStore().load()
    result = compare_augments(catalog, ['DA_HeartOfSteel', 'DA_CommerceCore', 'DA_GiantAndMighty'])
    assert [r['name'] for r in result['choices']] == ['心之抗防', '貿易核心', '巨大強悍']
    for query in ['貿易核心', '贸易中心']:
        row = next(r for r in augment_search(catalog, query) if r['id'] == 'DA_CommerceCore')
        assert row['name'] == '貿易核心'
        assert '免費商店重抽' in row['description']


def test_tw_special_conditions_use_game_names(monkeypatch):
    monkeypatch.setenv('TDE_TW', '1')
    library = CompLibrary(DataStore().load())
    for hero, expected in [('Xayah', '剎雅'), ('Rakan', '銳空'), ('Vi', '菲艾'), ('Jhin', '燼')]:
        guide = {'tier': 'X', 'builds': [{'unit': f'DA_{hero}19'}],
                 'required_items': ['DA_Heavenscale19_DangerousItem']}
        special = library._special_condition_from_guide(guide, inferred=True)
        assert ui_text(special['label']) == f'{expected}特殊條件「饕餮之卷」'
        guide['required_augments'] = ['DA_HeartOfSteel']
        special = library._special_condition_from_guide(guide)
        assert ui_text(special['label']) == f'{expected}特殊強化「心之抗防」'
    assert ui_text('晚霞') == '晚霞'


def test_bilingual_comp_search(monkeypatch):
    monkeypatch.setenv('TDE_TW', '1')
    library = CompLibrary(DataStore().load())
    def matches(query):
        return {row['id'] for row in library.entries(query=query, all_comps=True)}
    assert matches('阿璃')
    assert matches('阿狸') == matches('阿璃')
