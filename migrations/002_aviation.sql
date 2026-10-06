-- Domain model. Names follow the blueprint's schema; additions are marked (+).

CREATE TABLE fleets (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants UNIQUE, name text NOT NULL, model_seed int NOT NULL, now_day int NOT NULL, start_date date NOT NULL, created_at timestamptz NOT NULL DEFAULT now());   -- (+) seed and clock
SELECT enable_tenant_rls('fleets');

CREATE TABLE aircraft (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, tail_no text NOT NULL, model text NOT NULL, msn text NOT NULL, in_service_date date NOT NULL, sim_index int NOT NULL, overnights text[] NOT NULL, UNIQUE (tenant_id, tail_no));   -- (+) index, where it sleeps each weekday
SELECT enable_tenant_rls('aircraft');

CREATE TABLE components (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, aircraft_id uuid NOT NULL REFERENCES aircraft, ata_chapter text NOT NULL, part_no text NOT NULL, serial_no text NOT NULL, installed_at timestamptz, cycles_at_install int NOT NULL DEFAULT 0,
  position int NOT NULL, sim_index int NOT NULL, status text NOT NULL DEFAULT 'installed');   -- (+) engine position, index, status
SELECT enable_tenant_rls('components');

CREATE TABLE flights (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, aircraft_id uuid NOT NULL REFERENCES aircraft, flight_no text NOT NULL, depart_ts timestamptz NOT NULL, arrive_ts timestamptz NOT NULL, cycles int NOT NULL DEFAULT 1, sim_index int NOT NULL, day int NOT NULL);   -- (+)
SELECT enable_tenant_rls('flights');
CREATE INDEX flights_aircraft_day ON flights (tenant_id, aircraft_id, day);

CREATE TABLE telemetry (flight_id uuid NOT NULL REFERENCES flights, metric text NOT NULL, sample_idx bigint NOT NULL, value double precision NOT NULL, unit text NOT NULL, tenant_id uuid NOT NULL REFERENCES tenants, position int NOT NULL,   -- (+) engine position; one sample per flight phase summary
  PRIMARY KEY (flight_id, metric, sample_idx));
SELECT enable_tenant_rls('telemetry');

CREATE TABLE faults (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, aircraft_id uuid NOT NULL REFERENCES aircraft, flight_id uuid REFERENCES flights, code text NOT NULL, occurred_at timestamptz NOT NULL, severity text NOT NULL, cleared_at timestamptz, component_id uuid REFERENCES components, source text NOT NULL DEFAULT 'aircraft');   -- (+) component, source
SELECT enable_tenant_rls('faults');
CREATE INDEX faults_component ON faults (tenant_id, component_id, occurred_at);

CREATE TABLE maintenance_actions (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, aircraft_id uuid NOT NULL REFERENCES aircraft, component_id uuid REFERENCES components, performed_at timestamptz, action_type text NOT NULL, finding text, work_order text,
  ata_chapter text NOT NULL, cycles_on_wing int, unscheduled boolean NOT NULL DEFAULT false, status text NOT NULL DEFAULT 'done', planned_station text, planned_day int, plan_id uuid, created_by uuid, feedback_by uuid, feedback_at timestamptz);   -- (+) chapter, cycles, planning fields, feedback provenance
SELECT enable_tenant_rls('maintenance_actions');

CREATE TABLE health_predictions (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, component_id uuid NOT NULL REFERENCES components, asof timestamptz NOT NULL, health_index numeric NOT NULL, rul_cycles numeric NOT NULL, lower numeric NOT NULL, upper numeric NOT NULL, model_version text NOT NULL,
  evidence jsonb NOT NULL DEFAULT '{}');   -- (+) the fit, the anomaly score, the baseline, the flights it rests on
SELECT enable_tenant_rls('health_predictions');

CREATE TABLE parts_inventory (id uuid PRIMARY KEY, tenant_id uuid NOT NULL REFERENCES tenants, part_no text NOT NULL, station text NOT NULL, quantity int NOT NULL, lead_days int NOT NULL, unit_cost numeric NOT NULL);   -- (+)
SELECT enable_tenant_rls('parts_inventory');
