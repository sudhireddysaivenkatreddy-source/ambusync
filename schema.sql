CREATE DATABASE IF NOT EXISTS ambusync CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE ambusync;

CREATE TABLE IF NOT EXISTS users (
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(100) NOT NULL,
  email VARCHAR(150) NOT NULL UNIQUE,
  phone VARCHAR(20) NOT NULL,
  password_hash VARCHAR(255) NOT NULL,
  role ENUM('patient','driver','police','admin','hospital') NOT NULL,
  created_at DATETIME NOT NULL
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS hospitals (
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(150) NOT NULL,
  address VARCHAR(255) NULL,
  contact_person VARCHAR(100) NULL,
  lat DOUBLE NULL,
  lng DOUBLE NULL,
  phone VARCHAR(20) NULL,
  user_id INT NULL UNIQUE,
  FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS ambulances (
  id INT AUTO_INCREMENT PRIMARY KEY,
  reg_number VARCHAR(20) NOT NULL UNIQUE,
  type ENUM('BLS','ALS','ICU') NOT NULL DEFAULT 'BLS',
  status ENUM('available','busy','offline') NOT NULL DEFAULT 'offline',
  lat DOUBLE NULL,
  lng DOUBLE NULL,
  driver_id INT NULL UNIQUE,
  licence_no VARCHAR(40) NULL,
  approved TINYINT(1) NOT NULL DEFAULT 0,
  last_seen DATETIME NULL,
  FOREIGN KEY (driver_id) REFERENCES users(id) ON DELETE SET NULL
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS junctions (
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(120) NOT NULL,
  lat DOUBLE NOT NULL,
  lng DOUBLE NOT NULL,
  police_id INT NULL,
  congested TINYINT(1) NOT NULL DEFAULT 0,
  congestion_note VARCHAR(200) NULL,
  FOREIGN KEY (police_id) REFERENCES users(id) ON DELETE SET NULL
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS requests (
  id INT AUTO_INCREMENT PRIMARY KEY,
  patient_id INT NOT NULL,
  patient_name VARCHAR(100) NOT NULL,
  patient_age SMALLINT NOT NULL,
  contact_phone VARCHAR(20) NOT NULL,
  emergency_type VARCHAR(60) NOT NULL,
  severity ENUM('critical','serious','moderate') NOT NULL,
  notes VARCHAR(500) NULL,
  pickup_lat DOUBLE NOT NULL,
  pickup_lng DOUBLE NOT NULL,
  pickup_address VARCHAR(255) NULL,
  hospital_id INT NOT NULL,
  ambulance_id INT NULL,
  status ENUM('pending','assigned','to_pickup','to_hospital','completed','cancelled') NOT NULL DEFAULT 'pending',
  hospital_status ENUM('not_notified','notified','arrived') NOT NULL DEFAULT 'not_notified',
  route_pickup LONGTEXT NULL,
  route_hospital LONGTEXT NULL,
  progress_m DOUBLE NOT NULL DEFAULT 0,
  created_at DATETIME NOT NULL,
  assigned_at DATETIME NULL,
  picked_up_at DATETIME NULL,
  completed_at DATETIME NULL,
  hospital_notified_at DATETIME NULL,
  FOREIGN KEY (patient_id) REFERENCES users(id),
  FOREIGN KEY (hospital_id) REFERENCES hospitals(id),
  FOREIGN KEY (ambulance_id) REFERENCES ambulances(id) ON DELETE SET NULL
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS junction_alerts (
  id INT AUTO_INCREMENT PRIMARY KEY,
  request_id INT NOT NULL,
  junction_id INT NOT NULL,
  leg ENUM('pickup','hospital') NOT NULL,
  along_m DOUBLE NOT NULL,
  direction VARCHAR(30) NOT NULL,
  status ENUM('scheduled','approaching','cleared') NOT NULL DEFAULT 'scheduled',
  acknowledged TINYINT(1) NOT NULL DEFAULT 0,
  alerted_at DATETIME NULL,
  cleared_at DATETIME NULL,
  FOREIGN KEY (request_id) REFERENCES requests(id) ON DELETE CASCADE,
  FOREIGN KEY (junction_id) REFERENCES junctions(id) ON DELETE CASCADE
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS events (
  id INT AUTO_INCREMENT PRIMARY KEY,
  request_id INT NULL,
  kind VARCHAR(30) NOT NULL,
  message VARCHAR(300) NOT NULL,
  created_at DATETIME NOT NULL
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS police_duty (
  user_id INT PRIMARY KEY,
  active TINYINT(1) NOT NULL DEFAULT 0,
  updated_at DATETIME NOT NULL,
  FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB;
