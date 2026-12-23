"""Historical one-off migration; do not use for new deployments.

New schema changes must use the reviewed Alembic migration workflow.
"""

from sqlalchemy import inspect, text

from database import engine


def migrate():
    inspector = inspect(engine)

    if "User" not in inspector.get_table_names():
        raise RuntimeError('Table "User" does not exist.')

    columns = {column["name"] for column in inspector.get_columns("User")}

    if "role" in columns:
        print('Column "role" already exists. No schema change needed.')
    else:
        with engine.begin() as connection:
            connection.execute(
                text(
                    'ALTER TABLE "User" '
                    "ADD COLUMN role VARCHAR NOT NULL DEFAULT 'user'"
                )
            )
        print('Successfully added "role" column.')

    # Verify the column and its default value.
    inspector = inspect(engine)
    role_column = next(
        column for column in inspector.get_columns("User") if column["name"] == "role"
    )

    if not role_column["nullable"]:
        print("Verified: role column is NOT NULL.")
    else:
        raise RuntimeError("Verification failed: role column allows NULL.")

    print(f"Column definition: {role_column}")
    print("Migration verification completed.")


if __name__ == "__main__":
    migrate()
