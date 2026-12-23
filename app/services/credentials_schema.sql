CREATE TABLE IF NOT EXISTS Firm_Profile (
    Firm_ID INTEGER NOT NULL,
    Firm_History_ID INTEGER NOT NULL,
    Firm_Name TEXT NOT NULL,
    Firm_Legal_Name TEXT,
    Firm_Short_Name TEXT,
    Firm_Logo TEXT,
    Commencement_Dt TEXT,
    Firm_Type TEXT,
    Addr1 TEXT,
    Addr2 TEXT,
    Area TEXT,
    City TEXT,
    Pincode TEXT,
    District TEXT,
    State TEXT,
    Country TEXT,
    Primary_Phone TEXT,
    Alternate_Phone TEXT,
    Primary_Username TEXT,
    Website TEXT,
    Legal_Entity_Type TEXT,
    Legal_Reg_No TEXT,
    Legal_Constitution_Date TEXT,
    Direct_Tax_No TEXT,
    Indirect_Tax_No TEXT,
    Regd_Off_Address TEXT,
    Legal_Effective_From TEXT,
    Legal_Effective_To TEXT,
    Legal_Current_Status TEXT,
    Legal_Change_Reason TEXT,
    Legal_Document_Copy TEXT,
    Info_Note TEXT, "Firm_Logo_Data" TEXT, "Legal_Document_Data" TEXT,
    PRIMARY KEY (Firm_ID, Firm_History_ID)
);

CREATE TABLE IF NOT EXISTS Legal_Persons (
    Legal_Person_ID INTEGER PRIMARY KEY,
    Firm_ID INTEGER NOT NULL,
    Firm_History_ID INTEGER NOT NULL,
    Legal_Person_Name TEXT,
    Legal_Person_Association TEXT,
    Legal_Person_Designation TEXT,
    Legal_Auth_Signatory TEXT,
    Legal_Share REAL,
    Legal_Person_From TEXT,
    Legal_Person_To TEXT,
    Legal_Person_Address TEXT,
    Legal_Person_Phone TEXT,
    Legal_Person_Username TEXT,
    Legal_Person_Document_Copy TEXT,
    Legal_Person_Current_Status TEXT, "Legal_Person_Document_Data" TEXT,
    FOREIGN KEY (Firm_ID, Firm_History_ID) REFERENCES Firm_Profile (Firm_ID, Firm_History_ID)
);

CREATE TABLE IF NOT EXISTS Print_Entity (
    Print_Entity_ID INTEGER PRIMARY KEY,
    Is_Locked INTEGER NOT NULL DEFAULT 0,
    Print_Entity_Type TEXT,
    Entity_Name TEXT,
    Entity_No TEXT,
    Entity_Dt TEXT,
    Bank_Name TEXT,
    City_Branch TEXT,
    Account_Name TEXT,
    Account_No TEXT,
    IFSC_Code TEXT,
    Bank_Qr_Code TEXT,
    Bank_Upi_Id TEXT,
    Text_Name TEXT,
    Text_Note TEXT
, "Bank_Qr_Data" TEXT);

CREATE TABLE IF NOT EXISTS Print_Format (
    Print_Format_ID INTEGER PRIMARY KEY,
    Print_Format_Type TEXT,
    Print_Doc_Name TEXT,
    Print_Format_Name TEXT,
    Printer TEXT,
    Size TEXT,
    Orientation TEXT,
    Width TEXT,
    Height TEXT,
    Type TEXT,
    Top TEXT,
    Left TEXT,
    Bottom TEXT,
    Right TEXT
);

CREATE TABLE IF NOT EXISTS Reg_And_License (
    Reg_ID INTEGER PRIMARY KEY,
    UI_Module TEXT,
    Current_Status TEXT,
    Category TEXT,
    Type TEXT,
    Authority TEXT,
    Authority_Person TEXT,
    Authority_Address TEXT,
    Authority_Phone TEXT,
    Authority_Username TEXT,
    Authority_Website TEXT,
    Primary_Reg_No TEXT,
    Secondary_Ref_No TEXT,
    Issue_Dt TEXT,
    Valid_From TEXT,
    Valid_Until TEXT,
    Current_Fee NUMERIC,
    Current_Receipt_No TEXT,
    Current_Reg_Doc TEXT,
    Current_Inf_Note TEXT,
    Reminder_Days INTEGER,
    Renewal_Required INTEGER
, "Name" TEXT, "Current_Reg_Doc_Data" TEXT);

CREATE TABLE IF NOT EXISTS Renewals (
    Reg_ID INTEGER NOT NULL REFERENCES Reg_And_License (Reg_ID),
    History_ID INTEGER NOT NULL,
    UI_Module TEXT,
    Next_Valid_Until TEXT,
    Prev_Status TEXT,
    Prev_Primary_Reg_No TEXT,
    Prev_Secondary_Ref_No TEXT,
    Prev_Issue_Date TEXT,
    Prev_Valid_From TEXT,
    Prev_Valid_Until TEXT,
    Prev_Fee NUMERIC,
    Prev_Rec_No TEXT,
    Prev_Reg_Doc TEXT,
    Prev_Inf_Note TEXT, "Prev_Reg_Doc_Data" TEXT,
    PRIMARY KEY (Reg_ID, History_ID)
);

CREATE TABLE IF NOT EXISTS Business_Credentials_Draft (
            browser_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            payload TEXT NOT NULL,
            PRIMARY KEY (browser_id, kind)
        );
