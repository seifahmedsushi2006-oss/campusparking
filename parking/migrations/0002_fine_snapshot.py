from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("parking", "0001_initial")]
    # Also protects against accidental bulk updates outside the dashboard.
    operations = [migrations.RunSQL(
        """CREATE TRIGGER fixed_fine BEFORE UPDATE OF amount ON parking_fine
           WHEN NEW.amount != OLD.amount
           BEGIN SELECT RAISE(ABORT, 'Immutable fine amount'); END;""",
        "DROP TRIGGER fixed_fine",
    )]
