# PostgreSQL 16 with the extensions Azure Database for PostgreSQL Flexible Server also offers
FROM postgres:16
RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-16-hypopg postgresql-16-pgvector \
 && rm -rf /var/lib/apt/lists/*
RUN echo "shared_preload_libraries = 'pg_stat_statements'" >> /usr/share/postgresql/postgresql.conf.sample
