from jsonschema import Draft202012Validator
from tests.test_rest import http
from tests.test_access import setup,actors,engine,visible
from tests.test_scenarios import hierarchy
from tests.test_mcp import call,rpc

def test_successes_match_announced_output_schemas_and_relations(http):
    client,token,access,membership,owner=http
    hierarchy(access,owner)
    access.create_entity(owner,visible('port'))
    tools={row['name']:row for row in rpc(client,'tools/list')['tools']}
    cases=[('service_info',{}),('get_location',{'universe_id':'universe/coast','location_id':'location/port'}),
           ('get_scene',{'universe_id':'universe/coast','scene_id':'scene/dock'}),
           ('list_scenes',{'universe_id':'universe/coast','scenario_id':'scenario/light'})]
    for name,args in cases:
        result=call(client,name,args)
        assert not result.get('isError'),result
        Draft202012Validator(tools[name]['outputSchema']).validate(result['structuredContent'])
    created=call(client,'create_entity',{'universe_id':'universe/coast','entity':visible('new').model_dump()})
    Draft202012Validator(tools['create_entity']['outputSchema']).validate(created['structuredContent'])
    updated=call(client,'update_entity',{'universe_id':'universe/coast','entity_id':'location/new','patch':{'expected_revision':1,'name':{'fr':'Nouveau'}}})
    Draft202012Validator(tools['update_entity']['outputSchema']).validate(updated['structuredContent'])
    assert updated['structuredContent']['name']['fr']=='Nouveau'
