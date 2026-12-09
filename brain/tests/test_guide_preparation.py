from dofus_brain.guide_resolver import GuideResolver, arrival_dialogue_quotes, guide_dialogue_choice


def test_arrival_quote_recovers_npc_typo_without_taking_later_location():
    guide = {"supplemental": {"sections": [
        "In [4,-18] choose « Ask about the Duke » with Al Estop. Go to [7,-19] and choose « Ask about the book » with Aisling."
    ]}}
    assert arrival_dialogue_quotes(guide, (4, -18), "Al Etsop") == ["Ask about the Duke"]
    assert arrival_dialogue_quotes(guide, (7, -19), "Al Etsop") == []


def test_prepare_guide_extracts_explicit_choices_and_matches_current_npc():
    article = '''<p class="wp-block-paragraph">Solution de la quête « Espoirs et tragédies ».</p>
    <p class="wp-block-paragraph">Parlez à Lykhen Lesurviven. Choisissez
    « Lui demander s’il a cherché les 6 Dofus » puis « Soutenir son regard ».</p>'''
    resolver = GuideResolver(fetcher=lambda url: article.encode(), min_interval_s=0)
    previous = {'quest_id': 1634, 'found': True, 'guide': {'sections': ['primary']}}
    guide = resolver.prepare_guide(1634, 'Espoirs et tragédies', previous)
    assert guide['supplemental']['url'].endswith('solution-de-la-quete-espoirs-et-tragedies-dofus')
    options = [{'reply_id': 24903, 'text': "Lui souhaiter une bonne retraite et s'en aller"},
               {'reply_id': 24916, 'text': "Lui demander s'il a cherché les 6 Dofus"}]
    assert guide_dialogue_choice(guide, 'Lykhen Lesurviven', options)['reply_id'] == 24916
    assert guide_dialogue_choice(guide, 'Someone Else', options) is None
    assert guide_dialogue_choice(guide, 'Lykhen Lesurviven', options + [
        {'reply_id': 3, 'text': 'Soutenir son regard'}]) is None


def test_prepare_guide_keeps_primary_when_supplement_is_unavailable():
    def fail(url):
        raise OSError('offline')
    resolver = GuideResolver(fetcher=fail, min_interval_s=0)
    original = {'quest_id': 10, 'found': True, 'guide': {'sections': ['primary']}}
    result = resolver.prepare_guide(10, 'Test', original)
    assert result['guide']['sections'] == ['primary']
    assert result['supplemental'] is None
    assert result['preparation_version'] == 1


def test_unindexed_quest_discovery_transliterates_ligatures_and_checks_title():
    requested = []
    def fetch(url):
        requested.append(url)
        if url.endswith("/on-marche-sur-des-oeufs.html"):
            return b'<h2>On marche sur des oeufs</h2><div class="paragraph">Enter the tavern.</div>'
        raise OSError("unavailable")

    guide = GuideResolver(fetcher=fetch, min_interval_s=0).prepare_guide(1959, "On marche sur des œufs")
    assert requested[0].endswith("/on-marche-sur-des-oeufs.html")
    assert guide["found"] and guide["guide"]["sections"] == ["Enter the tavern."]
