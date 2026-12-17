CREATE TABLE IF NOT EXISTS users (
  id SERIAL PRIMARY KEY,
  name VARCHAR(100) NOT NULL,
  email VARCHAR(150) NOT NULL UNIQUE,
  phone VARCHAR(20) NOT NULL,
  password_hash VARCHAR(255) NOT NULL,
  role VARCHAR(20) NOT NULL CHECK (role IN ('patient','driver','police','admin','hospital')),
  created_at TIMESTAMP NOT NULL
);

CREATE TABLE IF NOT EXISTS hospitals (
  id SERIAL PRIMARY KEY,
  name VARCHAR(150) NOT NULL,
  address VARCHAR(255) NULL,
  contact_person VARCHAR(100) NULL,
  lat DOUBLE PRECISION NULL,
  lng DOUBLE PRECISION NULL,
  phone VARCHAR(20) NULL,
  user_id INT NULL UNIQUE,
  FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS ambulances (
  id SERIAL PRIMARY KEY,
  reg_number VARCHAR(20) NOT NULL UNIQUE,
  type VARCHAR(3) NOT NULL DEFAULT 'BLS' CHECK (type IN ('BLS','ALS','ICU')),
  status VARCHAR(10) NOT NULL DEFAULT 'offline' CHECK (status IN ('available','busy','offline')),
  lat DOUBLE PRECISION NULL,
  lng DOUBLE PRECISION NULL,
  driver_id INT NULL UNIQUE,
  licence_no VARCHAR(40) NULL,
  approved SMALLINT NOT NULL DEFAULT 0,
  last_seen TIMESTAMP NULL,
  FOREIGN KEY (driver_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS junctions (
  id SERIAL PRIMARY KEY,
  name VARCHAR(120) NOT NULL,
  lat DOUBLE PRECISION NOT NULL,
  lng DOUBLE PRECISION NOT NULL,
  police_id INT NULL,
  congested SMALLINT NOT NULL DEFAULT 0,
  congestion_note VARCHAR(200) NULL,
  FOREIGN KEY (police_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS requests (
  id SERIAL PRIMARY KEY,
  patient_id INT NOT NULL,
  patient_name VARCHAR(100) NOT NULL,
  patient_age SMALLINT NOT NULL,
  contact_phone VARCHAR(20) NOT NULL,
  emergency_type VARCHAR(60) NOT NULL,
  severity VARCHAR(10) NOT NULL CHECK (severity IN ('critical','serious','moderate')),
  notes VARCHAR(500) NULL,
  pickup_lat DOUBLE PRECISION NOT NULL,
  pickup_lng DOUBLE PRECISION NOT NULL,
  pickup_address VARCHAR(255) NULL,
  hospital_id INT NOT NULL,
  ambulance_id INT NULL,
  status VARCHAR(12) NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','assigned','to_pickup','to_hospital','completed','cancelled')),
  hospital_status VARCHAR(12) NOT NULL DEFAULT 'not_notified' CHECK (hospital_status IN ('not_notified','notified','arrived')),
  route_pickup TEXT NULL,
  route_hospital TEXT NULL,
  progress_m DOUBLE PRECISION NOT NULL DEFAULT 0,
  created_at TIMESTAMP NOT NULL,
  assigned_at TIMESTAMP NULL,
  picked_up_at TIMESTAMP NULL,
  completed_at TIMESTAMP NULL,
  hospital_notified_at TIMESTAMP NULL,
  FOREIGN KEY (patient_id) REFERENCES users(id),
  FOREIGN KEY (hospital_id) REFERENCES hospitals(id),
  FOREIGN KEY (ambulance_id) REFERENCES ambulances(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS junction_alerts (
  id SERIAL PRIMARY KEY,
  request_id INT NOT NULL,
  junction_id INT NOT NULL,
  leg VARCHAR(10) NOT NULL CHECK (leg IN ('pickup','hospital')),
  along_m DOUBLE PRECISION NOT NULL,
  direction VARCHAR(30) NOT NULL,
  status VARCHAR(12) NOT NULL DEFAULT 'scheduled' CHECK (status IN ('scheduled','approaching','cleared')),
  acknowledged SMALLINT NOT NULL DEFAULT 0,
  alerted_at TIMESTAMP NULL,
  cleared_at TIMESTAMP NULL,
  FOREIGN KEY (request_id) REFERENCES requests(id) ON DELETE CASCADE,
  FOREIGN KEY (junction_id) REFERENCES junctions(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS events (
  id SERIAL PRIMARY KEY,
  request_id INT NULL,
  kind VARCHAR(30) NOT NULL,
  message VARCHAR(300) NOT NULL,
  created_at TIMESTAMP NOT NULL
);

CREATE TABLE IF NOT EXISTS police_duty (
  user_id INT PRIMARY KEY,
  active SMALLINT NOT NULL DEFAULT 0,
  updated_at TIMESTAMP NOT NULL,
  FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
