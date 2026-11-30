"""
Adds Walkway.in_main_network and fills it in for the walkways already in the
database, so there's no need to re-import. After future imports, import_osm
calls services.mark_main_network(), which does the same thing.

The logic is copied here rather than imported from services.py, as Django
recommends: a migration must keep working even if the app code changes later.
"""
from collections import Counter

from django.db import migrations, models


def mark_main_network(apps, schema_editor):
    Walkway = apps.get_model("shade", "Walkway")
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT node, component FROM pgr_connectedComponents("
            "'SELECT id, source, target, length_m AS cost FROM shade_walkway')"
        )
        rows = cursor.fetchall()
    if not rows:
        return   # no walking network imported yet
    main = Counter(component for _, component in rows).most_common(1)[0][0]
    main_nodes = [node for node, component in rows if component == main]
    Walkway.objects.update(in_main_network=False)
    Walkway.objects.filter(source__in=main_nodes).update(in_main_network=True)


class Migration(migrations.Migration):

    dependencies = [
        ("shade", "0002_walkway"),
    ]

    operations = [
        migrations.AddField(
            model_name="walkway",
            name="in_main_network",
            field=models.BooleanField(
                default=True,
                help_text="False for small pieces that don't connect to the street network, e.g. corridors "
                          "inside buildings. Clicks only snap to walkways in the main network. "
                          "Set by services.mark_main_network().",
            ),
        ),
        migrations.RunPython(mark_main_network, reverse_code=migrations.RunPython.noop),
    ]
