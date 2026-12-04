from dataclasses import replace
from hashlib import sha256

import pytest

from veriarbor.block import Block
from veriarbor.component_package import pack, unpack
from veriarbor.contract import Contract
from veriarbor.effects import EffectContract
from veriarbor.port import Port
from veriarbor.variant import Variant


DIALECT = 'https://json-schema.org/draft/2020-12/schema'
CONTENT = {'main.py': b'pass\n'}
OPTIONS = {'entrypoint': 'main.py', 'dependencies': {}, 'applicability': {}}


def component(schema):
    port = Port('value', '1', 'output', Contract.create(schema, 'a portable value'))
    variant = Variant('v1', (('main.py', sha256(CONTENT['main.py']).hexdigest()),))
    return Block('example', 'project.value@1', (), (port,), EffectContract(), (variant,), 'v1')


def test_official_dialect_is_preserved_in_port_identity():
    schema = {'$schema': DIALECT, '$ref': '#/$defs/value', '$defs': {'value': {'type': 'string'}}}
    block = component(schema)
    package = pack(block, CONTENT, **OPTIONS)
    restored, content = unpack(package, available={}, context={})
    assert restored.output_ports == block.output_ports
    assert restored.output_ports[0].contract.schema == schema
    assert content == CONTENT
    without_dialect = {key: value for key, value in schema.items() if key != '$schema'}
    other = pack(component(without_dialect), CONTENT, **OPTIONS)
    assert package['identity'] != other['identity']


@pytest.mark.parametrize('schema', [
    {'$schema': DIALECT, '$ref': 'file:///C:/private/schema.json'},
    {'$schema': DIALECT, '$ref': 'https://unregistered.example/schema'},
    {'$schema': DIALECT, '$ref': '/etc/private-schema.json'},
    {'$schema': DIALECT, '$defs': {'bad': {'description': r'C:\private\schema.json'}}},
    {'$schema': 'https://unregistered.example/schema', 'type': 'string'},
    {'$schema': DIALECT, 'description': DIALECT},
])
def test_dialect_exception_does_not_cover_other_paths(schema):
    with pytest.raises(ValueError, match='host path'):
        pack(component(schema), CONTENT, **OPTIONS)


def test_dialect_exception_does_not_bypass_artifact_checks():
    block = component({'$schema': DIALECT, 'type': 'string'})
    with pytest.raises(ValueError, match='variant identity mismatch'):
        pack(block, {'main.py': b'unapproved bytes'}, **OPTIONS)
    traversal = replace(block.variant, artifacts=(('../main.py', sha256(CONTENT['main.py']).hexdigest()),))
    forged = replace(block, variants=(traversal,))
    with pytest.raises(ValueError, match='nonportable artifact path'):
        pack(forged, {'../main.py': CONTENT['main.py']}, **{**OPTIONS, 'entrypoint': '../main.py'})
