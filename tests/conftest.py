import pytest


@pytest.fixture
def factory_profile(tmp_path, monkeypatch):
    root = tmp_path / "factory"
    xml = root / "aisol/DesignSpace/DSPages/Language/en-us/xml/dsPreferences.xml"
    xml.parent.mkdir(parents=True)
    xml.write_text(
        '<prefs><item PreferenceID="PID_Show_Node_Location" value="0"/>'
        '<item PreferenceID="PID_Show_Node_Numbers" value="0"/>'
        '<item PreferenceID="PID_Export_Additional_Header" value="1"/>'
        '<item PreferenceID="PID_Export_File_Encoding" value="0"/></prefs>'
    )
    monkeypatch.setenv("AWP_ROOT242", str(root))
    return xml
