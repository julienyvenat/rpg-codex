"""Independent game reviewer browser journey, optional real hub/rules dependencies."""
import os
import pytest
if not os.environ.get('CODEX_TEST_HUB_ROOT') or not os.environ.get('CODEX_TEST_RULES_URL'):
    pytest.skip('Set real hub/rules integration environment', allow_module_level=True)
pytest.importorskip('playwright.sync_api')
from tests.studio_browser_harness import live_fixture,login
from playwright.sync_api import sync_playwright,expect
from rpg_codex.domain.search import IndexWorker


def test_independent_game_studio_journey(tmp_path):
    with live_fixture() as f,sync_playwright() as pw:
     b=pw.chromium.launch(headless=True);c=b.new_context(viewport={'width':390,'height':844});p=c.new_page();errors=[]
     p.on('pageerror',lambda e:errors.append(str(e)))
     def click(s):p.get_by_role('button',name=s,exact=True).click()
     def fill(s,v):
      if s.startswith('Identifiant de '):
       p.get_by_text('Options avancées · identifiant',exact=True).click()
      if s=='Référence':
       p.get_by_label('Rechercher par nom',exact=True).fill(v.rsplit('/',1)[-1])
       click('Rechercher');p.get_by_label('Choisir dans les résultats',exact=True).select_option(v)
      else:p.get_by_label(s,exact=True).fill(v)
     def choose(s,v):p.get_by_label(s,exact=True).select_option(v)
     def save():
      with p.expect_response(lambda r:r.request.method in ('POST','PATCH') and '/api/v1/' in r.url) as response:click('Enregistrer')
      assert response.value.status in (200,201),response.value.text()
      p.get_by_role('button',name='Modifier la fiche',exact=True).wait_for()
     def entity(section,slug,en,fr='',fields=None):
      click(section);click('Créer · '+section);fill('Identifiant de la fiche',slug);fill('Nom · English',en)
      if fr:fill('Nom · Français',fr)
      if fields:fields()
      save()
     def nested(kind,slug,name,fields=None):
      click('Ajouter · '+kind);fill('Identifiant de la fiche',slug);fill('Nom · English',name)
      if fields:fields()
      save()
     def openrow(section,name):
      click(section);p.locator('#content').get_by_role('button',name=name,exact=True).click();p.get_by_role('button',name='Modifier la fiche',exact=True).wait_for()
     try:
      me=login(p,f,'reviewadmin');click('Nouvel univers');click('Partir de zéro')
      fill('Identifiant de l’univers','review-world');fill('Nom · English','Frost March');fill('Nom · Français','Marche du givre');fill('Description · Français','Une enquête hivernale indépendante.');click('Créer l’univers');p.get_by_role('heading',name='Vérification des fiches',exact=True).wait_for();p.get_by_role('navigation',name='Navigation du Studio').get_by_role('button',name='Univers',exact=True).click();p.get_by_role('button',name='Modifier l’univers',exact=True).wait_for()
      choose('Campagne à associer',f.campaign.id);click('Associer la campagne');p.get_by_role('button',name='Dissocier cette campagne',exact=True).wait_for()
      entity('Lieux','abbey','Abbey','Abbaye',lambda:(fill('Terrain · Français','Neige'),fill('Population','12')))
      entity('Factions','wardens','Wardens','Veilleurs',lambda:fill('Raison d’être · Français','Garder le passage'))
      def npc():
       fill('Rôle · Français','Guide de montagne');p.get_by_label('Renseigner · Statistiques',exact=True).check();fill('Référence','rules:monster/wolf');fill('Points de vie','21')
      entity('PNJ','snow-guide','Snow guide','Guide des neiges',npc)
      click('Afficher les statistiques rules');expect(p.get_by_role('heading',name='Statistiques rules',exact=True)).to_be_visible();expect(p.get_by_text('21',exact=True).first).to_be_visible();assert 'CC-BY-4.0' in p.locator('#content').inner_text();assert p.locator('#content pre').count()==0
      p.locator('#content').screenshot(path=str(tmp_path/'stats390.png'))
      click('Modifier la fiche');fill('Récit · Français','Le guide connaît un col secret.');save();click('Modifier la fiche');expect(p.get_by_label('Récit · Français',exact=True)).to_have_value('Le guide connaît un col secret.');click('Annuler')
      click('Relations');click('Créer une relation');fill('Identifiant de la relation','guide-wardens');choose('Origine','npc/snow-guide');choose('Relation','member_of');choose('Destination','faction/wardens');click('Enregistrer');expect(p.get_by_role('button',name='Snow guide → Membre de → Wardens',exact=True)).to_be_visible()
      entity('Scénarios','winter','Winter mystery','Mystère hivernal',lambda:fill('Prémisse · Français','La cloche sonne sans personne.'))
      nested('Actes','investigate','Investigation',lambda:fill('Objectif · Français','Trouver le sonneur'))
      nested('Scènes','gate','Gate',lambda:(choose('Lieu','location/abbey'),fill('Objectif · Français','Entrer sans alarmer les veilleurs')))
      expect(p.get_by_text('Aucun élément visible.',exact=True)).to_have_count(2)
      openrow('Actes','Investigation');nested('Scènes','bell','Bell',lambda:fill('Position','1'))
      click('Modifier la fiche');click('Ajouter · Issues');fill('Identifiant','return-gate');fill('Texte · Français','Retourner à la porte');choose('Scène suivante','scene/gate');save()
      openrow('Scènes','Gate');click('Modifier la fiche');click('Ajouter · Issues');fill('Identifiant','to-bell');fill('Texte · English','Climb toward the bell');choose('Scène suivante','scene/bell');save()
      def encounter():
       click('Ajouter · Créatures');fill('Référence','rules:monster/wolf');fill('Effectif','2')
      nested('Rencontres','snow-wolves','Snow wolves',encounter)
      click('Modifier la fiche');fill('Effectif','4');save();openrow('Scènes','Gate')
      def clue():
       fill('Texte · Français','Des traces de cire bleue.');fill('Découverte · Français','SECRET_DISCOVERY_GM');choose('Visibilité de la ressource','players')
       for label in ('Informations · joueurs','Informations / Texte · joueurs','Informations / Découverte · joueurs'):p.get_by_label(label,exact=True).check()
      nested('Indices','wax','Wax',clue)
      p.locator('#campaign').select_option(f.campaign.id);click('Révélations');choose('Ressource à révéler','clue/wax');choose('Portée de la révélation','field');choose('Champ à révéler','data.text');click('Révéler');expect(p.get_by_role('status')).to_have_text('Révélation enregistrée.')
      # Fresh campaign-scoped projection, no raw MJ content.
      p.locator('#lang').select_option('fr');p.get_by_role('button',name='Prévisualiser joueur',exact=True).wait_for();click('Prévisualiser joueur');expect(p.get_by_text('Des traces de cire bleue.',exact=True)).to_be_visible();assert 'SECRET_DISCOVERY_GM' not in p.locator('body').inner_text();assert p.evaluate('document.documentElement.scrollWidth<=innerWidth')
      p.screenshot(path=str(tmp_path/'player390.png'),full_page=True)
      p.get_by_role('link',name='Retour au Studio',exact=True).click();p.locator('#new-universe').wait_for(state='visible');p.locator('#campaign').select_option(f.campaign.id)
      # Explicit worker is an operator action, distinct from UI writes.
      service=f.codex.state.runtime.get();IndexWorker(service.repository,service.embeddings).run(limit=100)
      p.locator('#lang').select_option('fr');click('Recherche');fill('Rechercher dans le nom et le récit','cire');choose('Type de fiche','clue');click('Rechercher');expect(p.get_by_text('1 résultat(s)',exact=True)).to_be_visible();expect(p.get_by_text('Des traces de cire bleue.',exact=True)).to_be_visible()
      pc=b.new_context(viewport={'width':390,'height':844});pp=pc.new_page();login(pp,f,'reviewplayer');pp.get_by_role('button',name='Indices',exact=True).wait_for();pp.locator('#lang').select_option('fr');pp.get_by_role('button',name='Indices',exact=True).click();pp.locator('#content').get_by_role('button',name='clue/wax',exact=True).click();expect(pp.get_by_text('Des traces de cire bleue.',exact=True)).to_be_visible();assert 'SECRET_DISCOVERY_GM' not in pp.locator('body').inner_text();assert pp.get_by_role('button',name='Modifier la fiche',exact=True).count()==0
      click('Révélations');row=p.locator('#content li').filter(has_text='Informations / Texte');expect(row).to_have_count(1);row.get_by_role('button',name='Retirer cette révélation',exact=True).click();expect(p.get_by_role('status')).to_have_text('Révélation retirée.')
      pp.reload();pp.get_by_role('button',name='Indices',exact=True).click();pp.locator('#content').get_by_role('button',name='clue/wax',exact=True).click();assert pp.get_by_text('Des traces de cire bleue.',exact=True).count()==0
      # Remove presence too, resource disappears from the player's list.
      p.locator('#content li').filter(has_text='Présence').get_by_role('button',name='Retirer cette révélation',exact=True).click();expect(p.get_by_role('status')).to_have_text('Révélation retirée.');pp.reload();pp.get_by_role('button',name='Indices',exact=True).click();expect(pp.get_by_text('Aucune ressource visible.',exact=True)).to_be_visible()
      pc.close();assert not errors,errors;assert p.evaluate('document.documentElement.scrollWidth<=innerWidth');print('PASS independent Studio10 functional journey ENFR/rules/relations/scenario-loop/search/partialreveal/revoke/player/390')
     finally:c.close();b.close()
