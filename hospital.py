import csv
import json
import os
import glob
import shutil
from datetime import datetime
from typing import List, Tuple

# File paths
PATIENTS_CSV = "patients.csv"
AUDIT_LOG = "audit.log"
BACKUP_DIR = "backups"

# Ensure backup dir exists
os.makedirs(BACKUP_DIR, exist_ok=True)


class HospitalSystem:
    """
    Manages patients, appointments, backups, audit logging, validation and rollback.
    - Patients: dict of id -> {id, name, diagnosis, medications:list}
    - Appointments: list of tuples (date, time, doctor, patient_id)
    """

    def __init__(self):
        self.patients = {}  # id -> patient dict
        self.appointments: List[Tuple[str, str, str, str]] = []  # (date, time, doctor, patient_id)
        self._load_patients_from_csv(PATIENTS_CSV)
        # Audit log exists or create
        if not os.path.exists(AUDIT_LOG):
            open(AUDIT_LOG, "a").close()

    # -------------------------
    # File and logging helpers
    # -------------------------
    def _log(self, action_type: str, payload: dict, message: str = ""):
        """
        Writes a JSON-line entry to audit.log to support rollback parsing.
        Format per line: {"timestamp":"...","action":"schedule","payload":{...},"message":"..."}
        """
        entry = {
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "action": action_type,
            "payload": payload,
            "message": message,
        }
        with open(AUDIT_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")

    def _read_audit_entries(self):
        entries = []
        if not os.path.exists(AUDIT_LOG):
            return entries
        with open(AUDIT_LOG, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    # Corrupted line: skip but note
                    entries.append({"action": "corrupted_line", "raw": line})
        return entries

    # -------------------------
    # Patients: load + helpers
    # -------------------------
    def _load_patients_from_csv(self, path):
        """Load patients from CSV into self.patients. CSV columns: id,name,diagnosis,medications (semicolon separated)"""
        self.patients = {}
        if not os.path.exists(path):
            # no CSV — start empty
            return
        try:
            with open(path, newline="", encoding="utf-8") as csvfile:
                reader = csv.DictReader(csvfile)
                for r in reader:
                    pid = str(r.get("id", "")).strip()
                    if not pid:
                        continue
                    meds = r.get("medications", "") or ""
                    meds_list = [m.strip() for m in meds.split(";") if m.strip()]
                    self.patients[pid] = {
                        "id": pid,
                        "name": r.get("name", "").strip(),
                        "diagnosis": r.get("diagnosis", "").strip(),
                        "medications": meds_list,
                    }
        except Exception as e:
            print(f"[ERROR] Failed to load patients CSV: {e}")

    def add_patient(self, pid: str, name: str, diagnosis: str = "", medications: List[str] = None):
        pid = str(pid)
        if medications is None:
            medications = []
        if pid in self.patients:
            raise ValueError(f"Patient ID {pid} already exists.")
        self.patients[pid] = {"id": pid, "name": name, "diagnosis": diagnosis, "medications": medications}
        self._log("add_patient", {"id": pid, "name": name, "diagnosis": diagnosis, "medications": medications},
                  f"Added patient {pid}")

    # -------------------------
    # Appointments
    # -------------------------
    def _appointment_conflict(self, date: str, time: str, doctor: str) -> bool:
        """
        Returns True if doctor has an appointment at the same date+time.
        Assumption: date format YYYY-MM-DD, time format HH:MM
        (Exact-time conflicts are forbidden. If you want duration-based overlaps, expand here.)
        """
        for (d, t, doc, pid) in self.appointments:
            if d == date and t == time and doc.lower() == doctor.lower():
                return True
        return False

    def schedule_appointment(self, date: str, time: str, doctor: str, patient_id: str):
        """
        Schedule if:
         - patient exists
         - no conflict for doctor at same date/time
        On success, append appointment tuple to self.appointments and log action (so it can be rolled back).
        """
        pid = str(patient_id)
        if pid not in self.patients:
            raise KeyError(f"Patient ID {pid} not found.")
        # Basic format validation
        try:
            datetime.strptime(date, "%Y-%m-%d")
            datetime.strptime(time, "%H:%M")
        except ValueError:
            raise ValueError("Date must be YYYY-MM-DD and time HH:MM.")
        # Conflict check
        if self._appointment_conflict(date, time, doctor):
            raise ValueError(f"Doctor {doctor} already has an appointment at {date} {time}.")
        appt = (date, time, doctor, pid)
        self.appointments.append(appt)
        self._log("schedule", {"appointment": {"date": date, "time": time, "doctor": doctor, "patient_id": pid}},
                  f"Scheduled appointment for ID {pid} with Dr.{doctor} at {date} {time}")
        return appt

    def cancel_appointment(self, date: str, time: str, doctor: str, patient_id: str):
        """
        Cancel an appointment: find exact tuple and remove. Log action for rollback.
        """
        appt = (date, time, doctor, str(patient_id))
        if appt not in self.appointments:
            raise ValueError("Appointment not found.")
        self.appointments.remove(appt)
        self._log("cancel", {"appointment": {"date": date, "time": time, "doctor": doctor, "patient_id": str(patient_id)}},
                  f"Canceled appointment for ID {patient_id} with Dr.{doctor} at {date} {time}")
        return appt

    # -------------------------
    # Reports and backups
    # -------------------------
    def generate_treatment_report(self):
        """
        Returns a dict grouped by diagnosis: diagnosis -> list of patients (id, name, meds)
        """
        report = {}
        for pid, p in self.patients.items():
            diag = p.get("diagnosis", "") or "Undiagnosed"
            report.setdefault(diag, []).append({"id": pid, "name": p.get("name", ""), "medications": p.get("medications", [])})
        # log generation (non-reversible)
        self._log("generate_report", {"report_groups": len(report)}, "Generated treatment report")
        return report

    def backup_records(self):
        """
        Write a JSON backup of patients + appointments.
        Keep backup files named by timestamp. Return backup path.
        """
        payload = {"patients": self.patients, "appointments": self.appointments, "created_at": datetime.utcnow().isoformat() + "Z"}
        filename = os.path.join(BACKUP_DIR, datetime.utcnow().strftime("backup_%Y%m%dT%H%M%SZ.json"))
        try:
            with open(filename, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2)
            self._log("backup", {"backup_file": filename}, f"Backup created {filename}")
            return filename
        except Exception as e:
            self._log("backup_failed", {"error": str(e)}, "Backup failed")
            raise

    def load_backup(self, filepath: str):
        """
        Load patients+appointments from a backup JSON file.
        Handles corrupted backup by trying previous backups, or falling back to CSV.
        """
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                payload = json.load(f)
            # Validate structure
            self.patients = {str(k): v for k, v in payload.get("patients", {}).items()}
            self.appointments = [tuple(a) for a in payload.get("appointments", [])]
            self._log("load_backup", {"file": filepath}, f"Loaded backup {filepath}")
            return True
        except (json.JSONDecodeError, ValueError) as e:
            self._log("backup_corrupted", {"file": filepath, "error": str(e)}, f"Corrupted backup {filepath}")
            # try older backups
            backups = sorted(glob.glob(os.path.join(BACKUP_DIR, "backup_*.json")), reverse=True)
            for b in backups:
                if b == filepath:
                    continue
                try:
                    with open(b, "r", encoding="utf-8") as f:
                        payload = json.load(f)
                    self.patients = {str(k): v for k, v in payload.get("patients", {}).items()}
                    self.appointments = [tuple(a) for a in payload.get("appointments", [])]
                    self._log("load_backup_fallback", {"used_file": b}, f"Loaded fallback backup {b}")
                    return True
                except Exception:
                    continue
            # fallback to CSV
            try:
                self._load_patients_from_csv(PATIENTS_CSV)
                self.appointments = []
                self._log("load_csv_fallback", {}, "Recovered from CSV as last resort after corrupted backups")
                return True
            except Exception:
                raise RuntimeError("All backups corrupted and CSV recovery failed.") from e
        except FileNotFoundError:
            raise FileNotFoundError(f"Backup file {filepath} not found.")

    # -------------------------
    # Rollback — undo last N appointment actions by parsing audit.log
    # -------------------------
    def rollback_last_actions(self, n: int = 3):
        """
        Parses audit.log from end and attempts to undo the last `n` reversible actions.
        Reversible actions implemented: "schedule" <-> "cancel"
        For each undone action, a new log entry "rollback" is appended describing what was undone.
        Non-reversible actions are skipped but counted only when we find reversible actions until we undo n actions.
        """
        if n <= 0:
            return 0
        entries = self._read_audit_entries()
        # iterate backwards
        undone = 0
        # We'll scan from last to first
        for entry in reversed(entries):
            if undone >= n:
                break
            if not isinstance(entry, dict):
                continue
            action = entry.get("action")
            if action == "schedule":
                payload = entry.get("payload", {})
                appt = payload.get("appointment")
                if appt:
                    try:
                        # inverse: cancel
                        tup = (appt["date"], appt["time"], appt["doctor"], str(appt["patient_id"]))
                        if tup in self.appointments:
                            self.appointments.remove(tup)
                            self._log("rollback_cancel", {"original_entry": entry}, f"Rollback: canceled appointment {tup}")
                        else:
                            # appointment not present in current state; still log attempt
                            self._log("rollback_cancel_noop", {"original_entry": entry}, f"Rollback attempted: appointment not present {tup}")
                        undone += 1
                    except Exception as e:
                        self._log("rollback_error", {"error": str(e), "original_entry": entry}, "Rollback error on schedule")
            elif action == "cancel":
                payload = entry.get("payload", {})
                appt = payload.get("appointment")
                if appt:
                    try:
                        tup = (appt["date"], appt["time"], appt["doctor"], str(appt["patient_id"]))
                        # inverse: restore appointment if no conflict
                        if self._appointment_conflict(tup[0], tup[1], tup[2]):
                            # can't restore due to conflict; log it
                            self._log("rollback_restore_conflict", {"original_entry": entry},
                                      f"Rollback could not restore {tup} due to conflict")
                        else:
                            self.appointments.append(tup)
                            self._log("rollback_restore", {"original_entry": entry}, f"Rollback: restored appointment {tup}")
                        undone += 1
                    except Exception as e:
                        self._log("rollback_error", {"error": str(e), "original_entry": entry}, "Rollback error on cancel")
            else:
                # not reversible (backup, report, add_patient, etc.) — skip
                continue
        self._log("rollback_summary", {"undone": undone, "requested": n}, f"Rollback completed: undone {undone}/{n}")
        return undone

    # -------------------------
    # Utilities: save current patients back to CSV (optional)
    # -------------------------
    def save_patients_to_csv(self, path=PATIENTS_CSV):
        """Overwrite patients.csv with current patient records"""
        fieldnames = ["id", "name", "diagnosis", "medications"]
        try:
            with open(path, "w", newline="", encoding="utf-8") as csvfile:
                writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
                writer.writeheader()
                for pid, p in self.patients.items():
                    meds = ";".join(p.get("medications", []))
                    writer.writerow({"id": pid, "name": p.get("name", ""), "diagnosis": p.get("diagnosis", ""), "medications": meds})
            self._log("save_csv", {"file": path}, f"Saved patients to {path}")
            return True
        except Exception as e:
            self._log("save_csv_failed", {"error": str(e)}, "Failed to save patients CSV")
            raise

    # -------------------------
    # Simple introspection helpers
    # -------------------------
    def list_appointments(self):
        return list(self.appointments)

    def list_patients(self):
        return dict(self.patients)


# -------------------------
# Example usage (run as script)
# -------------------------
if __name__ == "__main__":
    hs = HospitalSystem()

    # If patients.csv doesn't exist, create sample patients to demonstrate
    if not hs.patients:
        print("No patients found in CSV — creating sample patients.")
        hs.add_patient("101", "Alice Kumar", diagnosis="Flu", medications=["Paracetamol"])
        hs.add_patient("102", "Ravi Sharma", diagnosis="Hypertension", medications=["Amlodipine"])
        hs.save_patients_to_csv()

    # Schedule appointment (should log)
    try:
        appt = hs.schedule_appointment("2025-12-15", "10:00", "Dr. Mehta", "101")
        print("Scheduled:", appt)
    except Exception as e:
        print("Schedule error:", e)

    # Try scheduling a conflicting appointment (same doctor/date/time)
    try:
        hs.schedule_appointment("2025-12-15", "10:00", "Dr. Mehta", "102")
    except Exception as e:
        print("Expected conflict:", e)

    # Cancel appointment
    try:
        canceled = hs.cancel_appointment("2025-12-15", "10:00", "Dr. Mehta", "101")
        print("Canceled:", canceled)
    except Exception as e:
        print("Cancel error:", e)

    # Generate report
    report = hs.generate_treatment_report()
    print("Treatment report groups:", len(report))

    # Backup
    backup_path = hs.backup_records()
    print("Backup saved to:", backup_path)

    # Demonstrate rollback: schedule, then rollback last 1 (restores canceled appointment state)
    # Re-schedule and then rollback the scheduling
    print("Scheduling two appointments for rollback demo...")
    try:
        hs.schedule_appointment("2025-12-20", "09:00", "Dr. Singh", "101")
        hs.schedule_appointment("2025-12-20", "10:00", "Dr. Singh", "102")
    except Exception as e:
        print("Schedule error during demo:", e)

    print("Appointments before rollback:", hs.list_appointments())
    undone = hs.rollback_last_actions(2)
    print(f"Rolled back {undone} actions.")
    print("Appointments after rollback:", hs.list_appointments())
