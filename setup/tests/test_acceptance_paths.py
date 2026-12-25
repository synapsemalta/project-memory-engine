# Copyright 2026 Synapse Malta (Liam Debono)
# SPDX-License-Identifier: Apache-2.0
from types import SimpleNamespace
import uuid


def test_random_test_parent_does_not_trigger_unchanged_privacy_guard(package,monkeypatch):
    import core_acceptance
    from activate import load
    scripts=package/'codex-skills-folder/project-memory/scripts'
    legacy=load('privacy_path_legacy',scripts/'memory_db.py')
    foundation=load('privacy_path_foundation',scripts/'memory_v62.py')
    context=SimpleNamespace(c=SimpleNamespace(L=legacy))
    screened=lambda path:foundation.Foundation._metadata_is_screened(context,path)
    adversarial_uuid=uuid.UUID('12345678-9012-4abc-8efa-bcdefabcdefa')
    old='C:/Users/fixture/ProjectMemorySetupTests-'+adversarial_uuid.hex+'/project'
    assert not screened(old), 'The existing privacy guard must still reject a financial-looking path'
    monkeypatch.setattr(core_acceptance.uuid,'uuid4',lambda:adversarial_uuid)
    new='C:/Users/fixture/'+core_acceptance.private_test_name()+'/project'
    assert screened(new)
    assert not screened(new+'/Bearer '+'x'*20), 'Changing test names must not admit a credential prefix'
